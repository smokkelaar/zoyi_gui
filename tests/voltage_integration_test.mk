BUILD ?= build/voltage-integration-test
include Makefile
.PHONY: voltage-integration-test
voltage-integration-test: $(BUILD)/voltage_integration_test.exe
	./$(BUILD)/voltage_integration_test.exe
$(BUILD)/voltage_integration_test.o: tests/voltage_integration_test.cpp ui/mainwindow.h ui/waveview.h
	@mkdir -p $(dir $@)
	$(CXX) $(CXXFLAGS) $(CXX_INCS) -c $< -o $@
$(BUILD)/voltage_integration_test.exe: $(BUILD)/voltage_integration_test.o $(filter-out $(BUILD)/main.o,$(OBJS)) $(MOC_OBJS)
	$(CXX) -static -o $@ $^ $(QT_LIBS)
