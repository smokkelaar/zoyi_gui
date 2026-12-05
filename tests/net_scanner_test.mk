BUILD ?= build/plc-poc
include Makefile
.PHONY: net-scanner-test
net-scanner-test: $(BUILD)/net_scanner_test.exe
	./$(BUILD)/net_scanner_test.exe
$(BUILD)/net_scanner_test.o: tests/net_scanner_test.cpp ui/netscannerpanel.h ui/mainwindow.h
	@mkdir -p $(dir $@)
	$(CXX) $(CXXFLAGS) $(CXX_INCS) -c $< -o $@
$(BUILD)/net_scanner_test.exe: $(BUILD)/net_scanner_test.o $(filter-out $(BUILD)/main.o,$(OBJS)) $(MOC_OBJS)
	$(CXX) -static -o $@ $^ $(QT_LIBS)
