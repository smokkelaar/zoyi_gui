# Dedicated voltage-view and touchscreen regressions, without serial hardware.
BUILD ?= build/plc-poc
include Makefile
.PHONY: touch-view-test
touch-view-test: $(BUILD)/touch_view_test.exe
	./$(BUILD)/touch_view_test.exe
$(BUILD)/touch_view_test.o: tests/touch_view_test.cpp ui/waveview.h
	@mkdir -p $(dir $@)
	$(CXX) $(CXXFLAGS) $(CXX_INCS) -c $< -o $@
$(BUILD)/touch_view_test.exe: $(BUILD)/touch_view_test.o $(BUILD)/ui/waveview.o $(BUILD)/ui/controldock.o $(BUILD)/ui/theme.o $(BUILD)/moc_ui/waveview.o $(BUILD)/moc_ui/controldock.o
	$(CXX) -static -o $@ $^ $(QT_LIBS)
