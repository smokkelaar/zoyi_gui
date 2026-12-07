"""Repeat the measured Zoyi CP/PLC experiment, then inspect verified Beacons."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys

from capture_session import CP_CAPTURE_DEPTH


def main():
    root = Path(__file__).resolve().parent
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--port', default='COM3')
    ap.add_argument('--channel', type=int, choices=[1], default=1)
    ap.add_argument('--captures', type=int, default=20)
    ap.add_argument('--depth', type=int, choices=[65536, 131072, 262144], default=CP_CAPTURE_DEPTH)
    ap.add_argument('--existing', type=Path, help='Analyze a saved session without contacting the scope')
    ap.add_argument('--decoder-dir', type=Path, default=root/'hpgp-emis-rx')
    ap.add_argument('--output-root', type=Path, default=root.parent/'sessions')
    args = ap.parse_args()
    if not 1 <= args.captures <= 500:
        ap.error('Use 1..500 captures')
    if not args.decoder_dir.is_dir():
        ap.error('Missing hpgp-emis-rx beside the scripts; see DECODER.txt')
    folder = args.existing or args.output_root/datetime.now().strftime('%Y-%m-%d_%H-%M-%S-%f')
    if not args.existing:
        print('Close zoyi_gui. Recording CH%d through %s; the scope settings will be restored afterward.' % (args.channel,args.port), flush=True)
        captured = subprocess.run([sys.executable,str(root/'capture_session.py'),'--port',args.port,
            '--channel',str(args.channel),'--output',str(folder),'--mode','capture',
            '--captures',str(args.captures),'--preset','cp-negative','--timebase','1e-6',
            '--depth',str(args.depth)], check=False)
        if captured.returncode:
            print('Capture stopped with an error. Inspect session.json; no success is claimed.',flush=True)
            return captured.returncode
    report = folder/'batch-analysis.json'
    result = subprocess.run([sys.executable,str(root/'batch_decode.py'),str(folder),'--decoder-dir',str(args.decoder_dir),
                            '--output',str(report),'--max-seconds','180'],check=False)
    if result.returncode:
        return result.returncode
    rows = json.loads(report.read_text(encoding='utf-8'))['captures']
    beacons = []
    for row in rows:
        header = row['result'].get('header') or {}
        if not row['result'].get('header_crc_ok') or header.get('delimiter_type') != 0:
            continue
        source = Path(row['file'])
        output = source.with_suffix('.beacon.json')
        try:
            output.unlink(missing_ok=True)  # Never reuse a previous successful result after a failed run.
            process = subprocess.run([sys.executable,str(root/'decode_beacon.py'),'--input',str(source),
                '--sample-rate',str(row['result']['sample_rate_hz']),'--decoder-dir',str(args.decoder_dir),
                '--highpass-hz','1800000','--json-output',str(output)],capture_output=True,text=True,timeout=45)
            if not output.exists():
                item = {'status':'error','error':process.stderr[-1000:]}
            else:
                item = json.loads(output.read_text(encoding='utf-8'))
        except subprocess.TimeoutExpired:
            item = {'status':'timeout','header_crc_ok':True,'payload_decoded':False,'payload_crc_ok':False}
        beacons.append({'file':str(source),'result':item})
        if item.get('header_crc_ok') and item.get('payload_crc_ok') and item.get('beacon'):
            b = item['beacon']
            print(f"FULL BEACON: {source.name}: NID={b['network_id_hex']}, source TEI={b['source_tei']}, "
                  f"management entries={b['management_entry_count']}; CRC24 + CRC32 OK",flush=True)
        else:
            print(f"Header only: {source.name}: {item['status']}",flush=True)
    summary = dict(tested_beacons=len(beacons),valid_payloads=sum(bool(b['result'].get('payload_crc_ok')) for b in beacons),
                   captures=beacons,iso15118_decoded=False)
    (folder/'beacon-summary.json').write_text(json.dumps(summary,indent=2)+'\n',encoding='utf-8')
    print(f"Finished: {len(beacons)} valid Beacon headers, {summary['valid_payloads']} complete CRC-validated Beacon payloads.",flush=True)
    print(f'Recordings and results: {folder.resolve()}',flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
