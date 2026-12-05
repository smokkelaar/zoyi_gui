"""Passive SLAC / IPv6 / V2GTP / ISO 15118-2 decoder for received Ethernet frames.

No device or network access. feed_ethernet() only consumes complete supplied
frames (without FCS). The caller must enforce the RF/MAC integrity gate.
TCP bytes are never joined across a gap, reset, conflicting overlap or flow.
"""
from collections import OrderedDict
from dataclasses import dataclass, field
import ipaddress
import json
import math
from pathlib import Path
import struct
import subprocess
import time

HERE = Path(__file__).resolve().parent
MAX_MESSAGE = 131072
MAX_STREAM = 262144
SLAC_TYPES = {0x6008:'CM_SET_KEY', 0x6064:'CM_SLAC_PARM', 0x6068:'CM_START_ATTEN_CHAR',
              0x606c:'CM_ATTEN_CHAR', 0x6074:'CM_MNBC_SOUND', 0x6078:'CM_VALIDATE',
              0x607c:'CM_SLAC_MATCH', 0x6080:'CM_SLAC_USER_DATA', 0x6084:'CM_ATTEN_PROFILE'}
SCHEMAS = {'urn:iso:15118:2:2013:MsgDef':'ISO2', 'urn:din:70121:2012:MsgDef':'DIN'}

def mac(value): return ':'.join(f'{x:02x}' for x in value)

def checksum(data):
    if len(data)%2: data += b'\x00'
    total=sum(struct.unpack('!'+str(len(data)//2)+'H',data))
    while total>>16: total=(total&65535)+(total>>16)
    return (~total)&65535

def simplify(value):
    """Keep every EXI field while turning generated array wrappers into readable JSON."""
    if isinstance(value,list): return [simplify(v) for v in value]
    if not isinstance(value,dict): return value
    if set(value)<= {'characters','charactersLen'} and 'charactersLen' in value:
        return ''.join(chr(c) for c in value.get('characters',[])[:value['charactersLen']])
    if set(value)<= {'bytes','bytesLen'} and 'bytesLen' in value:
        return bytes(value.get('bytes',[])[:value['bytesLen']]).hex()
    if set(value)<= {'array','arrayLen'} and 'arrayLen' in value:
        return [simplify(v) for v in value.get('array',[])[:value['arrayLen']]]
    output={key:simplify(item) for key,item in value.items()}
    if 'Value' in output and 'Multiplier' in output and isinstance(output['Value'],int):
        multiplier=output['Multiplier']
        if isinstance(multiplier,int) and -12<=multiplier<=12:
            output['physical_value']=output['Value']*10.0**multiplier
            if 'Unit_name' in output: output['physical_unit']=output['Unit_name']
    return output

class ExiCodec:
    """One short-lived bounded child process per untrusted EXI document."""
    def __init__(self, path=None, timeout=4):
        self.path=Path(path) if path else HERE/'exi_codec/hlc_exi.exe'
        self.timeout=timeout
    def decode(self, payload, schema):
        if not payload or len(payload)>MAX_MESSAGE: raise ValueError('EXI payload size is invalid')
        if not self.path.is_file(): raise ValueError('Bundled EXI helper missing: '+str(self.path))
        flags=getattr(subprocess,'CREATE_NO_WINDOW',0)
        try:
            result=subprocess.run([str(self.path),'decode',schema],input=payload.hex(),
                                  text=True,capture_output=True,timeout=self.timeout,creationflags=flags)
        except subprocess.TimeoutExpired as exc: raise ValueError('EXI decoder timed out') from exc
        if len(result.stdout)>4*1024*1024: raise ValueError('EXI result exceeds limit')
        try: answer=json.loads(result.stdout)
        except (ValueError,TypeError) as exc: raise ValueError('EXI helper returned no valid result') from exc
        if result.returncode or not answer.get('ok'): raise ValueError(answer.get('error','EXI helper failed'))
        if answer.get('consumed_bytes') != len(payload): raise ValueError('EXI payload was not fully consumed')
        return simplify(answer['document'])

@dataclass
class TcpDirection:
    next_seq: int | None = None
    syn_seq: int | None = None
    pending: dict = field(default_factory=dict)
    buffer: bytearray = field(default_factory=bytearray)
    history: bytearray = field(default_factory=bytearray)
    midstream: bool = True
    invalid: bool = False
    tls: bool = False
    tls_cipher: bool = False
    resyncable: bool = False
    gap_seen: bool = False

@dataclass
class TcpFlow:
    seen: float
    directions: dict = field(default_factory=dict)
    offers: dict = field(default_factory=dict)
    schema: str | None = None
    namespace: str | None = None

class ProtocolSession:
    def __init__(self, codec=None, *, check_transport_checksums=True, max_flows=32, flow_timeout=120,
                 allow_gap_resync=False):
        self.codec=codec or ExiCodec()
        self.check_transport_checksums=check_transport_checksums
        self.max_flows=max(1,min(128,max_flows))
        self.flow_timeout=flow_timeout
        self.allow_gap_resync=allow_gap_resync
        self.reset()

    def reset(self):
        self.flows=OrderedDict()
        self.roles={}
        self.counter=0

    def event(self, context, protocol, name, status='decoded', summary='', details=None, raw=None):
        self.counter+=1
        src,dst=context.get('source',''),context.get('destination','')
        source_role=self.roles.get(src.split('%')[0],self.roles.get(src,''))
        destination_role=self.roles.get(dst.split('%')[0],self.roles.get(dst,''))
        event=dict(event_id=self.counter, timestamp=context['timestamp'],protocol=protocol,name=name,
                   status=status,summary=summary or name,source=src,destination=dst,
                   direction=f'{source_role} → {destination_role}' if source_role and destination_role else f'{src} → {dst}',
                   details=details or {})
        for key in ('flow','source_mac','destination_mac'):
            if key in context: event[key]=context[key]
        if raw is not None: event['raw_payload_hex']=raw.hex()
        return event

    def feed_ethernet(self, frame, timestamp=None):
        timestamp=time.time() if timestamp is None else float(timestamp)
        if not math.isfinite(timestamp): raise ValueError('Timestamp must be finite')
        context={'timestamp':timestamp,'source':'','destination':''}
        output=self.expire(timestamp)
        if len(self.roles)>512: self.roles.clear()
        try:
            frame=bytes(frame)
            if not 14<=len(frame)<=65589: raise ValueError('Truncated or oversized Ethernet frame')
            context.update(source=mac(frame[6:12]),destination=mac(frame[:6]))
            context.update(source_mac=context['source'],destination_mac=context['destination'])
            etype=int.from_bytes(frame[12:14],'big'); offset=14
            tags=[]
            for _ in range(2):
                if etype not in (0x8100,0x88a8): break
                if len(frame)<offset+4: raise ValueError('Truncated VLAN header')
                tags.append(int.from_bytes(frame[offset:offset+2],'big')&4095)
                etype=int.from_bytes(frame[offset+2:offset+4],'big'); offset+=4
            if etype==0x88e1: output+=self.slac(frame[offset:],context)
            elif etype==0x86dd: output+=self.ipv6(frame[offset:],context)
        except (ValueError,IndexError,struct.error) as error:
            output.append(self.event(context,'Ethernet','Invalid frame','partial',str(error),{'error':str(error)}))
        return output

    def slac(self, packet, context):
        if len(packet)<3: raise ValueError('Truncated HomePlug management header')
        mmv=packet[0]; mmtype=int.from_bytes(packet[1:3],'little')
        base,kind=mmtype&0xfffc,mmtype&3
        name=SLAC_TYPES.get(base,f'MME 0x{base:04x}')+'.'+('REQ','CNF','IND','RSP')[kind]
        details={'mmv':mmv,'mmtype':f'0x{mmtype:04x}'}
        if mmv!=1:
            return [self.event(context,'SLAC',name,'unsupported','Unsupported HomePlug management version',details,packet)]
        if len(packet)<5: raise ValueError('Truncated HomePlug fragmentation header')
        details.update(fragment_information=packet[3],fragment_sequence=packet[4])
        if packet[3]!=0 or packet[4]!=0:
            return [self.event(context,'SLAC',name,'partial','Fragmented management message; not reassembled',details,packet)]
        p=packet[5:]
        # These offsets refer only to the common ISO 15118 PEV/EVSE, unsecured
        # format. Reject other variants before interpreting IDs or learning roles.
        app_offset=15 if base==0x6064 and kind==1 else (0 if base in (0x6064,0x6068,0x606c,0x6074,0x607c) else None)
        if app_offset is not None and len(p)>=app_offset+2:
            app,security=p[app_offset:app_offset+2]
            if app!=0 or security!=0:
                details.update(application_type=app,security_type=security)
                return [self.event(context,'SLAC',name,'unsupported','Unsupported SLAC application/security variant; body retained raw',details,p)]
        def need(n):
            if len(p)<n: raise ValueError(f'{name}: truncated body ({len(p)}/{n} bytes)')
        def common():
            need(2); details.update(application_type=p[0],security_type=p[1])
        def run(start): details['run_id']=p[start:start+8].hex()
        def profile(start,n):
            need(start+n); values=list(p[start:start+n])
            details.update(attenuation_group_count=n,attenuation_groups_db=values,
                           mean_attenuation_db=round(sum(values)/len(values),2) if values else None)
        summary=name
        try:
            if base==0x6064 and kind==0:
                need(10); common();run(2);self.roles[context['source']]='EV'
                summary='EV requests SLAC matching parameters'
            elif base==0x6064 and kind==1:
                need(25);details.update(sound_target=mac(p[:6]),number_of_sounds=p[6],timeout_ms=p[7]*100,
                                        response_type=p[8],forwarding_station=mac(p[9:15]),application_type=p[15],security_type=p[16]);run(17)
                self.roles[context['source']]='EVSE';summary=f'EVSE requests {p[6]} sounds within {p[7]*100} ms'
            elif base==0x6068 and kind==2:
                need(19);common();details.update(number_of_sounds=p[2],timeout_ms=p[3]*100,response_type=p[4],forwarding_station=mac(p[5:11]));run(11)
                summary=f'Sounding starts: {p[2]} sounds'
            elif base==0x6074 and kind==2:
                need(52);common();details.update(sender_id=p[2:19].hex(),remaining_sounds=p[19],random=p[36:52].hex());run(20)
                summary=f'Sounding: {p[19]} sounds remaining'
            elif base==0x606c and kind in (2,3):
                need(51);common();details.update(source_address=mac(p[2:8]),source_id=p[16:33].hex(),response_id=p[33:50].hex());run(8)
                if kind==2:
                    need(52);details['number_of_sounds']=p[50];profile(52,p[51]);summary=f'Attenuation: {details["mean_attenuation_db"]} dB over {p[51]} groups'
                else:
                    details.update(result=p[50],result_name='Success' if p[50]==0 else 'Failure / reserved');summary=f'Attenuation response: {details["result_name"]}'
            elif base==0x6084 and kind==2:
                need(8);details['pev_mac']=mac(p[:6]);profile(8,p[6]);summary=f'Attenuation profile: {details["mean_attenuation_db"]} dB'
            elif base==0x6078 and kind in (0,1):
                need(3);details.update(signal_type=p[0],result=p[2],result_name={0:'Not ready',1:'Ready',2:'Success',3:'Failure',4:'Not required'}.get(p[2],'Reserved'))
                details['timer' if kind==0 else 'toggle_count']=p[1];summary=f'CP validation: {details["result_name"]}'
            elif base==0x607c and kind in (0,1):
                need(66 if kind==0 else 90);common();length=int.from_bytes(p[2:4],'little')
                if length!=(62 if kind==0 else 86): raise ValueError(name+': invalid match variable-field length')
                details.update(variable_field_length=length,pev_id=p[4:21].hex(),pev_mac=mac(p[21:27]),evse_id=p[27:44].hex(),evse_mac=mac(p[44:50]));run(50)
                self.roles[details['pev_mac']]='EV';self.roles[details['evse_mac']]='EVSE'
                if kind==1: details.update(network_id=p[66:73].hex(),nmk=p[74:90].hex())
                summary='SLAC match requested' if kind==0 else 'SLAC match confirmed; network ID and NMK received'
            elif base==0x6008 and kind==0:
                need(38);details.update(key_type=p[0],my_nonce=p[1:5].hex(),your_nonce=p[5:9].hex(),pid=p[9],prn=int.from_bytes(p[10:12],'little'),pmn=p[12],cco_capability=p[13],network_id=p[14:21].hex(),new_eks=p[21],new_key=p[22:38].hex());summary='PLC key configuration request (usually local host/modem traffic)'
            elif base==0x6008 and kind==1:
                need(14);details.update(result=p[0],my_nonce=p[1:5].hex(),your_nonce=p[5:9].hex(),pid=p[9],prn=int.from_bytes(p[10:12],'little'),pmn=p[12],cco_capability=p[13])
                details['result_interpretation']={0:'Standard success',1:'Vendor-dependent result (Qualcomm confirmation)'}.get(p[0],'Reserved / vendor-dependent result')
                summary='PLC key configuration: '+details['result_interpretation']
            else:
                return [self.event(context,'SLAC',name,'unsupported','Recognized management header; body not implemented',details,p)]
            event=self.event(context,'SLAC',name,summary=summary,details=details,raw=p)
            if 'run_id' in details: event['session']=details['run_id']
            return [event]
        except ValueError as error:
            return [self.event(context,'SLAC',name,'partial',str(error),{'error':str(error),'mmtype':details['mmtype']},p)]

    def ipv6(self, packet, context):
        if len(packet)<40 or packet[0]>>4!=6: raise ValueError('Invalid IPv6 header')
        length=int.from_bytes(packet[4:6],'big')
        if length==0: raise ValueError('IPv6 jumbograms are unsupported')
        if len(packet)<40+length: raise ValueError('Truncated IPv6 packet')
        raw_src,raw_dst=packet[8:24],packet[24:40]
        src,dst=str(ipaddress.IPv6Address(raw_src)),str(ipaddress.IPv6Address(raw_dst))
        context={**context,'source':src,'destination':dst}
        if context['source_mac'] in self.roles: self.roles[src]=self.roles[context['source_mac']]
        if context['destination_mac'] in self.roles: self.roles[dst]=self.roles[context['destination_mac']]
        next_header=packet[6];body=packet[40:40+length]
        for _ in range(8):
            if next_header not in (0,43,60): break
            if len(body)<2: raise ValueError('Truncated IPv6 extension header')
            count=(body[1]+1)*8
            if len(body)<count: raise ValueError('Truncated IPv6 extension body')
            next_header,body=body[0],body[count:]
        if next_header in (44,50,51):
            return [self.event(context,'IPv6','Fragmented/encrypted IPv6','unsupported','IPv6 fragments or IPsec cannot be decoded by this receiver',{'next_header':next_header})]
        if next_header==58 and len(body)>=24 and body[0] in (135,136):
            return [self.event(context,'IPv6','Neighbor solicitation' if body[0]==135 else 'Neighbor advertisement',summary='IPv6 address discovery',details={'target':str(ipaddress.IPv6Address(body[8:24]))})]
        if next_header not in (6,17): return []
        pseudo=raw_src+raw_dst+struct.pack('!I3xB',len(body),next_header)
        if self.check_transport_checksums and checksum(pseudo+body)!=0:
            return [self.event(context,'TCP' if next_header==6 else 'UDP','Checksum failed','partial','Transport checksum failed; application payload rejected')]
        if next_header==17:
            if len(body)<8: raise ValueError('Truncated UDP header')
            sport,dport,size,check=struct.unpack('!HHHH',body[:8])
            if size!=len(body) or check==0: raise ValueError('Invalid IPv6 UDP length or zero checksum')
            context.update(source=f'[{src}]:{sport}',destination=f'[{dst}]:{dport}')
            if sport!=15118 and dport!=15118: return []
            return self.v2gtp(body[8:],context,None,datagram=True)
        if len(body)<20: raise ValueError('Truncated TCP header')
        sport,dport,sequence=struct.unpack('!HHI',body[:8]);offset=(body[12]>>4)*4
        if offset<20 or offset>len(body): raise ValueError('Invalid TCP data offset')
        endpoint_a,endpoint_b=f'[{src}]:{sport}',f'[{dst}]:{dport}'
        context.update(source=endpoint_a,destination=endpoint_b,flow=' ↔ '.join(sorted((endpoint_a,endpoint_b))))
        self.roles[endpoint_a]=self.roles.get(src,'');self.roles[endpoint_b]=self.roles.get(dst,'')
        return self.tcp(body[offset:],sequence,body[13],context)

    def expire(self,timestamp):
        output=[]
        for key,flow in list(self.flows.items()):
            if timestamp-flow.seen>self.flow_timeout:
                output+=self.flush_flow(key,flow,'TCP flow timed out with missing bytes',timestamp)
                del self.flows[key]
        return output

    def flush_flow(self,key,flow,reason,timestamp):
        events=[]
        for src,d in flow.directions.items():
            if d.buffer or d.pending:
                events.append(self.event({'timestamp':timestamp,'source':src,'destination':key[1] if src==key[0] else key[0],'flow':' ↔ '.join(key)},'TCP','Incomplete message','partial',reason,{'buffered_bytes':len(d.buffer),'out_of_order_bytes':sum(map(len,d.pending.values()))}))
        return events

    def flush(self, timestamp=None):
        timestamp=time.time() if timestamp is None else float(timestamp)
        events=[]
        for key,flow in self.flows.items(): events+=self.flush_flow(key,flow,'Capture ended before the complete message arrived',timestamp)
        self.flows.clear()
        return events

    def tcp(self,payload,sequence,flags,context):
        key=tuple(sorted((context['source'],context['destination'])))
        output=[]
        if key not in self.flows:
            if len(self.flows)>=self.max_flows:
                old,flow=self.flows.popitem(last=False)
                output+=self.flush_flow(old,flow,'Flow capacity reached',context['timestamp'])
            self.flows[key]=TcpFlow(context['timestamp'])
        flow=self.flows[key];flow.seen=context['timestamp'];self.flows.move_to_end(key)
        d=flow.directions.setdefault(context['source'],TcpDirection())
        if flags&2 and (d.syn_seq!=sequence or d.invalid):
            if not flags&16:
                output+=self.flush_flow(key,flow,'A new TCP connection replaced an incomplete capture',context['timestamp'])
                flow=TcpFlow(context['timestamp']);self.flows[key]=flow
            d=TcpDirection(next_seq=(sequence+1)&0xffffffff,syn_seq=sequence,midstream=False)
            flow.directions[context['source']]=d
        if flags&4:
            output+=self.flush_flow(key,flow,'TCP reset before message completion',context['timestamp'])
            del self.flows[key]
            return output+[self.event(context,'TCP','Reset','partial','Peer reset the TCP connection')]
        sequence=(sequence+(1 if flags&2 else 0))&0xffffffff
        if payload and (not d.invalid or (d.resyncable and self.allow_gap_resync)):
            if d.next_seq is None: d.next_seq=sequence
            distance=((sequence-d.next_seq+0x80000000)&0xffffffff)-0x80000000
            if self.allow_gap_resync and not d.tls and (distance>0 or (d.resyncable and distance>=0)):
                if self.independent_exi_boundary(payload,flow):
                    output.append(self.event(context,'TCP','Capture gap','partial',
                        'Missing TCP bytes; resumed at a separately validated complete EXI document',
                        {'missing_sequence_bytes':max(0,distance),'discarded_partial_bytes':len(d.buffer),
                         'discarded_out_of_order_bytes':sum(map(len,d.pending.values())),
                         'preceding_tcp_gap':True}))
                    d.pending.clear();d.buffer.clear();d.history.clear()
                    d.next_seq=sequence;d.invalid=False;d.resyncable=False;d.gap_seen=True
                    distance=0
            if d.invalid: return output
            if distance<0:
                overlap=min(-distance,len(payload))
                # Compare the overlapping suffix when still retained. Identical retransmits
                # are harmless; conflicting bytes invalidate the flow, never a guess.
                low=max(distance,-len(d.history));high=min(0,distance+len(payload))
                if low<high and d.history[len(d.history)+low:len(d.history)+high]!=payload[low-distance:high-distance]:
                    d.invalid=True
                    return output+[self.event(context,'TCP','Conflicting overlap','partial','Different bytes at the same TCP sequence; stream rejected')]
                payload=payload[overlap:];sequence=(sequence+overlap)&0xffffffff
                distance=max(0,distance+overlap)
            if payload:
                old=d.pending.get(sequence)
                if old is not None:
                    overlap=min(len(old),len(payload))
                    if old[:overlap]!=payload[:overlap]:
                        d.invalid=True
                        return output+[self.event(context,'TCP','Conflicting retransmission','partial','Conflicting TCP retransmission rejected')]
                    if len(old)>len(payload): payload=old
                pending_size=sum(map(len,d.pending.values()))-len(old or b'')+len(payload)
                if distance>MAX_STREAM or pending_size+len(d.buffer)>MAX_STREAM or (len(d.pending)>=128 and old is None):
                    d.invalid=True;d.pending.clear();d.buffer.clear()
                    return output+[self.event(context,'TCP','Reassembly limit','partial','TCP gap/buffer exceeds the capture limit')]
                # Detect overlaps in pending segments too, including different segment sizes.
                for other,data in d.pending.items():
                    delta=((other-sequence+0x80000000)&0xffffffff)-0x80000000
                    a=max(0,delta);b=min(len(payload),delta+len(data))
                    if a<b and payload[a:b]!=data[a-delta:b-delta]:
                        d.invalid=True
                        return output+[self.event(context,'TCP','Conflicting overlap','partial','Conflicting out-of-order bytes rejected')]
                d.pending[sequence]=payload
                while True:
                    found=False
                    for seq,data in list(d.pending.items()):
                        delta=((seq-d.next_seq+0x80000000)&0xffffffff)-0x80000000
                        if delta<=0:
                            del d.pending[seq];data=data[min(len(data),-delta):]
                            if data:
                                d.buffer.extend(data);d.history.extend(data);d.history=d.history[-65536:]
                                d.next_seq=(d.next_seq+len(data))&0xffffffff
                            found=True;break
                    if not found: break
                output+=self.consume_stream(d,flow,context)
        if flags&1:
            if d.buffer or d.pending:
                output.append(self.event(context,'TCP','Incomplete message','partial','TCP closed with incomplete or missing application bytes'))
            d.buffer.clear();d.pending.clear();d.invalid=True
        return output

    def independent_exi_boundary(self,payload,flow):
        """No scanning: only a complete EXI at byte zero of this TCP segment.

        A fresh decoder attempt proves a unique schema and complete consumption
        before any earlier partial bytes are discarded. Unknown negotiation,
        TLS, mere header matches and short bodies can never authorize resync.
        """
        if len(payload)<8 or payload[:4]!=b'\x01\xfe\x80\x01': return False
        size=int.from_bytes(payload[4:8],'big')
        if not 0<size<=MAX_MESSAGE or len(payload)<8+size: return False
        if flow.namespace and not flow.schema: return False
        successes=0
        for schema in ([flow.schema] if flow.schema else ['SAP','ISO2','DIN']):
            try: document=self.codec.decode(payload[8:8+size],schema)
            except (ValueError,OSError): continue
            if schema=='SAP':
                valid=len(document)==1 and next(iter(document)) in ('supportedAppProtocolReq','supportedAppProtocolRes')
            else: valid=len(document.get('V2G_Message',{}).get('Body',{}))==1
            successes+=bool(valid)
        return successes==1

    def consume_stream(self,d,flow,context):
        output=[]
        while len(d.buffer)>=2:
            if d.buffer[:2]==b'\x01\xfe' and not d.tls:
                if len(d.buffer)<8: break
                length=int.from_bytes(d.buffer[4:8],'big')
                if not 0<length<=MAX_MESSAGE:
                    d.invalid=True;d.buffer.clear()
                    return output+[self.event(context,'V2GTP','Invalid length','partial','V2GTP message length exceeds limit or is empty')]
                if len(d.buffer)<8+length: break
                packet=bytes(d.buffer[:8+length]);del d.buffer[:8+length]
                events=self.v2gtp(packet,context,flow)
                for event in events:
                    event['details']['capture_started_midstream']=d.midstream
                    if d.gap_seen:
                        event['details'].update(preceding_tcp_gap=True,tcp_continuity_complete=False)
                        if event['status']=='decoded': event['status']='inferred'
                output+=events
            elif d.buffer[0] in (20,21,22,23,24) and d.buffer[1]==3:
                if len(d.buffer)<5: break
                length=int.from_bytes(d.buffer[3:5],'big')
                if length>18432:
                    d.invalid=True;d.buffer.clear()
                    return output+[self.event(context,'TLS','Invalid record','partial','TLS record exceeds supported size')]
                if len(d.buffer)<length+5: break
                record=bytes(d.buffer[:length+5]);del d.buffer[:length+5];d.tls=True
                name={20:'ChangeCipherSpec',21:'Alert',22:'Handshake',23:'ApplicationData',24:'Heartbeat'}[record[0]]
                details={'record_type':record[0],'legacy_version':f'{record[1]:02x}{record[2]:02x}','record_length':length,'plaintext_available':False}
                if record[0]==22 and not d.tls_cipher and length>=4 and int.from_bytes(record[6:9],'big')<=length-4:
                    details['handshake_type']=record[5]
                    details['handshake_name']={1:'ClientHello',2:'ServerHello',11:'Certificate',12:'ServerKeyExchange',13:'CertificateRequest',14:'ServerHelloDone',15:'CertificateVerify',16:'ClientKeyExchange',20:'Finished'}.get(record[5],'Other / encrypted')
                    name+=' / '+details['handshake_name']
                if record[0] in (20,23): d.tls_cipher=True
                output.append(self.event(context,'TLS',name,'encrypted','TLS record observed; ISO 15118 plaintext is unavailable',details))
            else:
                d.invalid=True;d.resyncable=not d.tls;d.buffer.clear()
                return output+[self.event(context,'TCP','Unrecognized stream','partial',
                    'No complete V2GTP/TLS boundary at captured stream start; waiting for '+
                    ('an independently validated message boundary' if self.allow_gap_resync and not d.tls else 'a new connection'))]
        return output

    def v2gtp(self,packet,context,flow,datagram=False):
        if len(packet)<8 or packet[:2]!=b'\x01\xfe':
            return [self.event(context,'V2GTP','Invalid header','partial','Unsupported version or truncated V2GTP header',raw=packet)]
        kind,size=struct.unpack('!HI',packet[2:8]);payload=packet[8:]
        if size!=len(payload) or size>MAX_MESSAGE:
            return [self.event(context,'V2GTP','Incomplete payload','partial','V2GTP payload length does not match captured bytes',{'payload_type':kind,'declared_length':size,'available_length':len(payload)})]
        if kind in (0x9000,0x9001):
            request=kind==0x9000;name='SECCDiscoveryReq' if request else 'SECCDiscoveryRes'
            if len(payload)!=(2 if request else 20):
                return [self.event(context,'SDP',name,'partial','Invalid SDP payload size',raw=payload)]
            security,transport=payload[-2:]
            details={'security':{0:'TLS',16:'No TLS'}.get(security,f'Reserved ({security})'),'transport':{0:'TCP',16:'UDP'}.get(transport,f'Reserved ({transport})')}
            self.roles[context['source']]='EV' if request else 'EVSE';self.roles[context['destination']]='EVSE' if request else 'EV'
            if not request:
                address=str(ipaddress.IPv6Address(payload[:16]));port=int.from_bytes(payload[16:18],'big')
                details.update(evse_ipv6=address,evse_port=port);self.roles[address]='EVSE'
            return [self.event(context,'SDP',name,summary=('EV requests charger endpoint' if request else f'EVSE endpoint [{address}]:{port}')+'; '+details['security'],details=details,raw=payload)]
        if datagram or kind!=0x8001:
            return [self.event(context,'V2GTP',f'Payload 0x{kind:04x}','unsupported','Unsupported V2GTP payload type or transport',{'payload_type':kind},payload)]
        return self.exi(payload,context,flow)

    def exi(self,payload,context,flow):
        errors=[];decoded=[]
        schemas=[flow.schema] if flow and flow.schema else ['SAP','ISO2','DIN']
        if flow and flow.namespace and not flow.schema:
            return [self.event(context,'ISO 15118','Unsupported negotiated schema','unsupported',flow.namespace,{'namespace':flow.namespace},payload)]
        for schema in schemas:
            try: document=self.codec.decode(payload,schema)
            except (ValueError,OSError) as exc: errors.append(f'{schema}: {exc}');continue
            decoded.append((schema,document))
        if len(decoded)!=1:
            return [self.event(context,'ISO 15118','EXI undecoded','partial','EXI rejected or schema ambiguous; raw payload retained',{'errors':errors,'candidate_schemas':[d[0] for d in decoded]},payload)]
        schema,document=decoded[0]
        if schema=='SAP':
            name=next(iter(document));fields=document[name]
            if flow and name=='supportedAppProtocolReq':
                offers=fields.get('AppProtocol',[])
                ids=[offer['SchemaID'] for offer in offers]
                if len(ids)!=len(set(ids)):
                    return [self.event(context,'SAP',name,'partial','Duplicate offered schema IDs',document,payload)]
                flow.offers={offer['SchemaID']:offer['ProtocolNamespace'] for offer in offers}
            if flow and name=='supportedAppProtocolRes' and fields.get('ResponseCode') in (0,1):
                flow.namespace=flow.offers.get(fields.get('SchemaID'))
                flow.schema=SCHEMAS.get(flow.namespace)
            details={'document':document,'selected_namespace':flow.namespace if flow else None}
            return [self.event(context,'SAP',name,summary=('Supported charging protocols offered' if name.endswith('Req') else 'Application protocol selection: '+str(details['selected_namespace'] or 'request not captured')),details=details,raw=payload)]
        message=document.get('V2G_Message',{})
        body=message.get('Body',{})
        if len(body)!=1 or 'BodyElement' in body: return [self.event(context,'ISO 15118','Invalid EXI body','partial','Expected exactly one concrete application message',document,payload)]
        name=next(iter(body));fields=body[name]
        summary=name
        if 'ResponseCode_name' in fields: summary+=': '+fields['ResponseCode_name']
        # Useful numeric values are flattened into summaries; all decoded fields remain
        # available in document, including nested limits, meter information and certificates.
        interesting=[]
        def collect(obj,prefix=''):
            if not isinstance(obj,dict): return
            for key,val in obj.items():
                if isinstance(val,dict) and 'physical_value' in val:
                    interesting.append(f'{key}={val["physical_value"]:g} {val.get("physical_unit","")}')
                elif key in ('EVRESSSOC','ChargingSession','EVSEProcessing_name','EVReady','ChargingComplete'):
                    interesting.append(f'{key}={val}')
                elif isinstance(val,dict): collect(val,key)
        collect(fields)
        if interesting: summary+='; '+'; '.join(interesting[:4])
        details={'document':document,'schema':schema,'schema_negotiated':bool(flow and flow.schema),
                 'schema_inferred':not bool(flow and flow.schema),
                 'schema_note':'Captured SAP selection' if flow and flow.schema else 'Schema inferred; SAP handshake was not captured'}
        event=self.event(context,'ISO15118-2' if schema=='ISO2' else 'DIN70121',name,
                         status='decoded' if flow and flow.schema else 'inferred',summary=summary,details=details,raw=payload)
        event['session']=message.get('Header',{}).get('SessionID','')
        return [event]
