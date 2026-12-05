# Run from the repository root in an MSYS2 UCRT64 shell.
BUILD ?= build/plc-poc
include Makefile
.PHONY: gui-capture-test
gui-capture-test: $(BUILD)/gui_capture_test.exe
	./$(BUILD)/gui_capture_test.exe
$(BUILD)/gui_capture_test.o: tests/gui_capture_test.cpp ui/mainwindow.h
	@mkdir -p $(dir $@)
	$(CXX) $(CXXFLAGS) $(CXX_INCS) -c $< -o $@
$(BUILD)/gui_capture_test.exe: $(BUILD)/gui_capture_test.o $(filter-out $(BUILD)/main.o,$(OBJS)) $(MOC_OBJS)
	$(CXX) -static -o $@ $^ $(QT_LIBS)
