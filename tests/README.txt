PLC GUI capture regression test (Windows static Qt)

Requirements: the MSYS2 UCRT64 static Qt packages used by the main Makefile.
From the repository root inside an MSYS2 UCRT64 shell:

    make -f tests/gui_capture_test.mk gui-capture-test -j2

To build the application and run the test together:

    make -f tests/gui_capture_test.mk all gui-capture-test -j2

BUILD defaults to build/plc-poc; override it on the make command line if needed.
The test uses the real MainWindow capture handler and does not show a window.
It does not run an event loop or connect to a device. Settings are isolated in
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
The decoder is held logically busy during this test; Python and hardware
are not needed. Real RF reception and the decoder are tested separately.
