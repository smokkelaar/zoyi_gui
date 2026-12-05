"""Generate synthetic, checksummed Ethernet traffic with REAL encoded EXI.

This is an offline decoder demonstration, not an actual vehicle recording or
a complete standards-conformance charging session. No packets are transmitted.
"""
import argparse
import ipaddress
import json
from pathlib import Path
import struct
import subprocess
from hlc_protocols import checksum, HERE

EV=bytes.fromhex('020000000001');EVSE=bytes.fromhex('020000000002')
EVIP=ipaddress.IPv6Address('fe80::1').packed;EVSEIP=ipaddress.IPv6Address('fe80::2').packed
RUN=bytes.fromhex('1020304050607080'); SESSION=bytes.fromhex('0123456789abcdef')

def characters(text): return {'charactersLen':len(text),'characters':list(text.encode())}
def binary(value): return {'bytesLen':len(value),'bytes':list(value)}
def physical(value,unit,multiplier=0): return dict(Value=value,Unit=unit,Multiplier=multiplier)
def array(value): return {'arrayLen':len(value),'array':value}
def iso(name,body): return {'V2G_Message':{'Header':{'SessionID':binary(SESSION)},'Body':{name:body}}}

def documents():
    status=dict(EVReady=1,EVErrorCode=0,EVRESSSOC=48)
    evse_status=dict(NotificationMaxDelay=0,EVSENotification=0,EVSEStatusCode=1,EVSEIsolationStatus=1)
    return [
        ('SAP','supportedAppProtocolReq',{'supportedAppProtocolReq':{'AppProtocol':array([
            dict(ProtocolNamespace=characters('urn:iso:15118:2:2013:MsgDef'),VersionNumberMajor=2,VersionNumberMinor=0,SchemaID=1,Priority=1)])}}),
        ('SAP','supportedAppProtocolRes',{'supportedAppProtocolRes':dict(ResponseCode=0,SchemaID=1)}),
        ('ISO2','SessionSetupReq',iso('SessionSetupReq',{'EVCCID':binary(EV)})),
        ('ISO2','SessionSetupRes',iso('SessionSetupRes',{'ResponseCode':1,'EVSEID':characters('DE*DEMO*E0001')})),
        ('ISO2','ServiceDiscoveryReq',iso('ServiceDiscoveryReq',{})),
        ('ISO2','AuthorizationReq',iso('AuthorizationReq',{})),
        ('ISO2','AuthorizationRes',iso('AuthorizationRes',{'ResponseCode':0,'EVSEProcessing':0})),
        ('ISO2','ChargeParameterDiscoveryReq',iso('ChargeParameterDiscoveryReq',dict(RequestedEnergyTransferMode=2,
          DC_EVChargeParameter=dict(DC_EVStatus=status,EVMaximumCurrentLimit=physical(125,3),EVMaximumVoltageLimit=physical(450,4))))),
        ('ISO2','CableCheckReq',iso('CableCheckReq',{'DC_EVStatus':status})),
        ('ISO2','PreChargeReq',iso('PreChargeReq',dict(DC_EVStatus=status,EVTargetVoltage=physical(398,4),EVTargetCurrent=physical(2,3)))),
        ('ISO2','PowerDeliveryReq',iso('PowerDeliveryReq',dict(ChargeProgress=0,SAScheduleTupleID=1))),
        ('ISO2','CurrentDemandReq',iso('CurrentDemandReq',dict(DC_EVStatus=status,EVTargetCurrent=physical(320,3,-1),
                     EVTargetVoltage=physical(400,4),ChargingComplete=0))),
        ('ISO2','CurrentDemandRes',iso('CurrentDemandRes',dict(ResponseCode=0,DC_EVSEStatus=evse_status,
                     EVSEPresentVoltage=physical(3995,4,-1),EVSEPresentCurrent=physical(318,3,-1),EVSECurrentLimitAchieved=0,
                     EVSEVoltageLimitAchieved=0,EVSEPowerLimitAchieved=0,EVSEID=characters('DE*DEMO*E0001'),SAScheduleTupleID=1))),
        ('ISO2','ChargingStatusReq',iso('ChargingStatusReq',{'_unused':0})),
        ('ISO2','ChargingStatusRes',iso('ChargingStatusRes',dict(ResponseCode=0,EVSEID=characters('DE*DEMO*E0001'),SAScheduleTupleID=1,
                     EVSEMaxCurrent=physical(16,3),AC_EVSEStatus=dict(NotificationMaxDelay=0,EVSENotification=0,RCD=0)))),
        ('ISO2','SessionStopReq',iso('SessionStopReq',{'ChargingSession':0})),
        ('ISO2','SessionStopRes',iso('SessionStopRes',{'ResponseCode':0})),
    ]

def encode(schema,document):
    result=subprocess.run([str(HERE/'exi_codec/hlc_exi.exe'),'encode',schema],input=json.dumps(document),capture_output=True,text=True,timeout=8,
                          creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    answer=json.loads(result.stdout)
    if result.returncode or not answer.get('ok'): raise ValueError(answer)
    return bytes.fromhex(answer['hex'])

def ethernet(body,etype=0x86dd,response=False):
    return (EV if response else EVSE)+(EVSE if response else EV)+struct.pack('!H',etype)+body

def mme(mmtype,payload,response=False): return ethernet(bytes([1])+struct.pack('<H',mmtype)+b'\0\0'+payload,0x88e1,response)

def ip(body,proto,response=False):
    src,dst=(EVSEIP,EVIP) if response else (EVIP,EVSEIP)
    return ethernet(struct.pack('!IHBB',6<<28,len(body),proto,64)+src+dst+body,response=response)

def udp(payload,response=False):
    src,dst=(EVSEIP,EVIP) if response else (EVIP,EVSEIP)
    ports=(15118,50000) if response else (50000,15118)
    segment=struct.pack('!HHHH',*ports,len(payload)+8,0)+payload
    csum=checksum(src+dst+struct.pack('!I3xB',len(segment),17)+segment) or 65535
    return ip(segment[:6]+struct.pack('!H',csum)+segment[8:],17,response)

def tcp(payload,sequence,response=False,flags=0x18,ack=0,source_port=50001):
    src,dst=(EVSEIP,EVIP) if response else (EVIP,EVSEIP)
    ports=(15118,source_port) if response else (source_port,15118)
    segment=struct.pack('!HHIIBBHHH',*ports,sequence&0xffffffff,ack,5<<4,flags,65535,0,0)+payload
    csum=checksum(src+dst+struct.pack('!I3xB',len(segment),6)+segment)
    return ip(segment[:16]+struct.pack('!H',csum)+segment[18:],6,response)

def v2g(payload,kind=0x8001): return b'\x01\xfe'+struct.pack('!HI',kind,len(payload))+payload

def demo_frames(fixtures):
    common=b'\0\0';pev_id=b'DEMO-PEV'.ljust(17,b'\0');evse_id=b'DEMO-EVSE'.ljust(17,b'\0')
    match=pev_id+EV+evse_id+EVSE+RUN+bytes(8)
    frames=[mme(0x6064,common+RUN),mme(0x6065,bytes([255])*6+bytes([10,6,1])+EV+common+RUN,True),
            mme(0x606a,common+bytes([10,6,1])+EV+RUN),
            mme(0x6076,common+pev_id+bytes([9])+RUN+bytes(8)+bytes(range(16))),
            mme(0x606e,common+EV+RUN+pev_id+evse_id+bytes([10,58])+bytes(range(20,78)),True),
            mme(0x606f,common+EV+RUN+pev_id+evse_id+b'\0'),
            mme(0x607c,common+struct.pack('<H',62)+match),
            mme(0x607d,common+struct.pack('<H',86)+match+bytes.fromhex('01020304050607')+b'\0'+bytes(range(16)),True),
            udp(v2g(bytes([16,0]),0x9000)),udp(v2g(EVSEIP+struct.pack('!HBB',15118,16,0),0x9001),True),
            tcp(b'',100,flags=2),tcp(b'',500,True,0x12,101)]
    sequences={False:101,True:501}
    for index,f in enumerate(fixtures):
        response=f['name'].endswith('Res');data=v2g(bytes.fromhex(f['hex']));seq=sequences[response]
        if index==0:
            cut=9;frames += [tcp(data[:cut],seq,response),tcp(data[cut:],seq+cut,response),tcp(data[:cut],seq,response)]
        else: frames.append(tcp(data,seq,response))
        sequences[response]+=len(data)
    # Separate TLS connection: demonstrates explicit encryption labeling.
    frames += [tcp(b'',900,flags=2,source_port=50002),
               tcp(b'\x16\x03\x03\x00\x04\x01\x00\x00\x00',901,source_port=50002),
               tcp(b'\x17\x03\x03\x00\x10'+bytes(range(16)),910,source_port=50002)]
    return frames

def write_pcap(path,frames):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('wb') as output:
        output.write(struct.pack('<IHHIIII',0xa1b2c3d4,2,4,0,0,65535,1))
        for i,frame in enumerate(frames):
            stamp=1806796800+i*.1
            output.write(struct.pack('<IIII',int(stamp),int((stamp%1)*1e6),len(frame),len(frame)));output.write(frame)

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--output',type=Path,default=HERE/'fixtures/hlc_demo.pcap')
    args=ap.parse_args()
    fixtures=[]
    for schema,name,document in documents(): fixtures.append(dict(schema=schema,name=name,hex=encode(schema,document).hex(),document=document))
    args.output.parent.mkdir(exist_ok=True,parents=True)
    args.output.with_suffix('.exi.json').write_text(json.dumps({'synthetic':True,'description':__doc__,'messages':fixtures},indent=2)+'\n')
    frames=demo_frames(fixtures);write_pcap(args.output,frames)
    print(f'{args.output}: {len(frames)} synthetic Ethernet frames, {len(fixtures)} actual EXI messages')

if __name__=='__main__': main()
