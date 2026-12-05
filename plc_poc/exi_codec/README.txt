OFFLINE EXI CODEC FOR THE LIVE PLC VIEWER

The executable hlc_exi.exe decodes SAP (SupportedAppProtocol), ISO 15118-2,
and DIN 70121 EXI documents with EVerest's generated libcbv2g codecs. It
returns every populated schema field as JSON. The Python protocol layer adds
readable arrays, text, hexadecimal byte strings, enum names and physical units.
It does not open a serial port or network interface or send charging commands.

Build on Windows, from the repository root:
  Add your MSYS2 UCRT64 bin directory to PATH (gcc and g++).
  python plc_poc/exi_codec/build_codec.py --jobs 3

No download is needed at build or run time. The pinned source subset and
licenses are under vendor/. The resulting executable is statically linked;
no MinGW runtime DLLs are required. Copy hlc_exi.exe into the same relative
plc_poc/exi_codec directory in the distributed app. Keep the license notices.
The generated build/ directory and executable are excluded from Git.

One-shot CLI (stdin is hex for decode, generated schema JSON for encode):
  hlc_exi.exe decode ISO2
  hlc_exi.exe decode SAP
  hlc_exi.exe decode DIN
The encode operation exists for reproducible offline fixtures, not transmission.

The live Python wrapper enforces a 4-second subprocess deadline and 128 KiB
EXI input bound. Helpers read at most 256 KiB from stdin, accept only complete
documents without trailing bytes, and convert failures to explicit JSON errors.
Each message runs in a separate process, containing a native-code failure.

Limits:
- Schema-generated array/string limits are those of this pinned libcbv2g
  version. A document beyond those limits is retained raw and reported as
  undecoded, not silently simplified or advertised as valid.
- Successful EXI decoding means syntactically decoded fields. It is not a
  validation of signatures, certificates, authorization or charging safety.
- ISO 15118-20 is identified by negotiation but is not decoded by this build.
- TLS payloads cannot be decoded without session secrets. Only record metadata
  is displayed, explicitly marked encrypted.

Protocol entry point:
  ProtocolSession.feed_ethernet(frame_without_fcs, unix_timestamp) -> events
  ProtocolSession.flush(unix_timestamp) -> final incomplete-stream events
  ProtocolSession.reset()
The RF caller is responsible for admitting only integrity-validated Ethernet
frames. IPv6 TCP/UDP checksums are checked by default. Per-direction TCP
assembly is bounded, follows sequence numbers (including wrap), suppresses
retransmissions, and rejects conflicting bytes. Missing bytes are never joined
to fabricate an application message. Schema choice is shared by both directions
of one TCP flow. Without the SAP exchange, a unique compatible EXI schema is
marked inferred; multiple valid schema candidates remain ambiguous.
For lossy RF recordings, the optional allow_gap_resync=True permits resuming
ONLY at byte zero of a later TCP segment carrying a complete, independently
decoded EXI document with exactly one compatible schema. Old partial bytes
are discarded, a gap diagnostic is emitted, and subsequent messages in that
direction stay marked inferred with preceding_tcp_gap=true until a new TCP
connection. This never repairs or claims receipt of the missing messages.
The strict default is False and waits for missing bytes or a new connection.
Fragmented HomePlug management messages and IPv6 fragments are explicitly
reported as unsupported/partial. Unfragmented SLAC matching messages, including
sound, attenuation, validation, match and visible set-key traffic, are decoded.

Offline verification:
  cd plc_poc
  python -m unittest -v test_hlc_protocols
  python make_hlc_demo.py

fixtures/hlc_demo.pcap is SYNTHETIC. Its binary EXI messages are actually encoded
with this codec, then decoded via Ethernet/IPv6/TCP/V2GTP. It demonstrates SLAC,
SDP, protocol negotiation, useful DC/AC message fields and encrypted TLS status.
It mixes AC/DC examples to exercise the viewer; it is not a complete compliant
charging session or evidence of successful reception from an actual vehicle.
The .exi.json sidecar preserves the schema documents and binary payloads.
An independent DIN test vector from upstream tests/din/session_setup.cpp is
also checked. No physical car test has been performed for this update.

See THIRD_PARTY.txt for exact revisions, upstream URLs and license locations.
