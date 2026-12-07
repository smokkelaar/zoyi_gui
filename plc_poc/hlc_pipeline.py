"""Persistent receive-only RF -> validated Ethernet -> charging protocol session."""
from datetime import datetime
import math


def capture_time(job):
    value = job.get('received_utc')
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if parsed.tzinfo is None:
                raise ValueError('Capture timestamp must include its UTC offset')
            stamp = parsed.timestamp()
            if math.isfinite(stamp):
                return stamp
        except (ValueError, OverflowError, OSError):
            pass
    raise ValueError('Capture needs a valid received_utc timestamp for stream reassembly')


class HlcPipeline:
    def __init__(self, decoder_dir, decode=None, link=None, protocols=None):
        if decode is None or link is None:
            from decode_link import decode_link, LinkSession
            decode = decode or decode_link
            link = link or LinkSession()
        if protocols is None:
            from hlc_protocols import ProtocolSession
            protocols = ProtocolSession(allow_gap_resync=True)
        self.decoder_dir, self.decode = decoder_dir, decode
        self.link, self.protocols = link, protocols
        self.last_timestamp = None

    def process(self, job):
        result = self.decode(job['path'], job['sample_rate_hz'], self.decoder_dir,
                             channel=job.get('channel', 2), highpass_hz=1_800_000)
        return self.accept(job, result)

    def accept(self, job, result):
        """Apply stateless RF results in capture order to the shared protocol session."""
        timestamp = capture_time(job)
        self.last_timestamp = timestamp
        frames = self.link.accept(result)
        messages = []
        for frame in frames:
            # Defense at the layer boundary: a plausible Ethernet header alone
            # is never evidence that RF reception produced a complete message.
            if not result.get('header_crc_ok') or frame.get('mac_icv_ok') is not True:
                continue
            raw = bytes.fromhex(frame['data_hex'])
            for message in self.protocols.feed_ethernet(raw, timestamp):
                message = dict(message)
                message['reception'] = dict(source='scope RF', mac_icv_ok=True,
                    source_inputs=frame.get('source_inputs', [job['path']]),
                    timestamp_basis='PC capture receipt; not RF transmit time')
                messages.append(message)
        if result.get('header_crc_ok') and not frames and result.get('status') != 'valid_beacon':
            header = result.get('header') or {}
            link_status = result.get('link_status') or result.get('status', 'header_only')
            quality = ('header_only' if result.get('status') == 'valid_control_header' else
                       'unsupported' if result.get('status') == 'unsupported_payload' else
                       'encrypted' if 'missing_key' in link_status else
                       'invalid' if link_status == 'link_rejected' else
                       'partial' if link_status in ('waiting_for_mac_frame', 'no_verified_phy_blocks', 'incomplete_payload')
                       else 'header_only')
            messages.append(dict(protocol='HomePlug', name=header.get('type_name', 'PHY header'),
                status=quality, timestamp=timestamp,
                summary=result.get('error') or '; '.join(result.get('link_diagnostics', [])) or
                        ('Control frame header received' if quality == 'header_only' else
                         'PHY header received; no complete Ethernet message in this capture'),
                details=dict(header=header, link_status=link_status,
                             payload_crc_ok=bool(result.get('payload_crc_ok')))))
        result['protocol_messages'] = messages
        result['iso15118_decoded'] = any(m.get('protocol') == 'ISO15118-2' and
            m.get('status') == 'decoded' for m in messages)
        return result, messages

    def flush(self):
        return self.protocols.flush(self.last_timestamp)
