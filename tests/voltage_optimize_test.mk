BUILD ?= build/voltage-test
include Makefile
.PHONY: voltage-optimize-test
voltage-optimize-test: $(BUILD)/voltage_optimize_test.exe
	./$(BUILD)/voltage_optimize_test.exe
$(BUILD)/voltage_optimize_test.o: tests/voltage_optimize_test.cpp core/voltageoptimize.h core/framepump.h core/scpiclient.h ui/controldock.h
	@mkdir -p $(dir $@)
	$(CXX) $(CXXFLAGS) $(CXX_INCS) -c $< -o $@
$(BUILD)/voltage_optimize_test.exe: $(BUILD)/voltage_optimize_test.o $(BUILD)/core/framepump.o $(BUILD)/core/scpiclient.o $(BUILD)/core/measure.o $(BUILD)/ui/controldock.o $(BUILD)/ui/theme.o $(BUILD)/moc_core/framepump.o $(BUILD)/moc_core/scpiclient.o $(BUILD)/moc_ui/controldock.o
	$(CXX) -static -o $@ $^ $(QT_LIBS)
