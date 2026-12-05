PLC GUI capture regression test (Windows static Qt)

Requirements: the MSYS2 UCRT64 static Qt packages used by the main Makefile.
From the repository root inside an MSYS2 UCRT64 shell:

    make -f tests/gui_capture_test.mk gui-capture-test -j2

To build the application and run the test together:

    make -f tests/gui_capture_test.mk all gui-capture-test -j2

BUILD defaults to build/plc-poc; override it on the make command line if needed.
The test uses the real MainWindow capture handler and does not show a window.
It processes GUI events while testing a fake Python backend, but does not
connect to a device. Serial commands are disconnected from the actual worker
before the subprocess tests begin. Settings are isolated in
an automatically removed temporary directory. Synthetic capture files use
reserved sequence numbers 2147483600 and above in the normal capture folder;
only files created by this invocation with those names are removed afterwards.
On an assertion failure those files may remain for diagnosis.

Checks: CH2 default, independent CH1/CH2 selection and sample values, actual
sample-rate and input metadata, exact little-endian float32 storage, per-input
sequence deduplication, high-pass choice/CLI snapshot while retaining unfiltered
samples, Beacon/header decoder snapshot selection and dual-CRC success summary,
rejecting running/decimated captures, and preserving
all nine recordings while the decoder queue is limited to eight entries.
For live monitoring it also checks fragmented, malformed and oversized JSONL,
CRC-gated network fields, the 100-row history, the exact port/channel arguments,
exclusive serial handoff, graceful STOP over stdin, reconnect only after both
restoration confirmation and process exit, failed restoration, cancelled
handoff, missing Python, and waiting for restoration when closing the window.
Pending decode rows become Saved for later on finish, preserving completed
results and recording deferral in the row details.
The live tests require python on PATH. The fake backend uses only Python's
standard library and never opens a serial port. No actual decoder, RF signal
or hardware is needed; real reception and decoder correctness are tested
separately. The manual decoder remains logically busy during capture tests.

SLAC / ISO 15118 extension:
The same target also checks the separate bounded protocol table, source
packet timestamps, inferred/partial/encrypted labels, preserved selection,
real replay_session.py JSONL replay and synthetic-demo labeling. Replay is a
separate read-only subprocess; tests assert no USB ownership changes.
