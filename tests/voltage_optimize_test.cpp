#include <QApplication>
#include <QElapsedTimer>
#include <QLabel>
#include <QPushButton>
#include <QSerialPort>
#include <QSettings>
#include <QTemporaryDir>
#include <QTimer>
#include <QtPlugin>
#include <deque>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <limits>
#include "core/voltageoptimize.h"
#define private public
#include "core/framepump.h"
#include "core/scpiclient.h"
#include "ui/controldock.h"
#undef private
Q_IMPORT_PLUGIN(QWindowsIntegrationPlugin)

static void check(bool value, const char *what) {
    if (!value) { std::fprintf(stderr, "FAIL: %s\n", what); std::exit(1); }
}
static bool near(double a, double b) { return std::abs(a-b) < 1e-8; }
static void checkFit(double low, double high, double probe, double expectedScale) {
    const auto fit = voltage::fit(low, high, probe);
    check(fit.valid && near(fit.scale, expectedScale), "smallest supported hardware range selected");
    check(-4*fit.scale-fit.offset <= low+1e-9 && 4*fit.scale-fit.offset >= high-1e-9, "visible interval contained");
    check(std::abs(fit.offset) <= 4*fit.scale+1e-9, "hardware offset limit respected");
    check(near(fit.offset/fit.scale*20, std::round(fit.offset/fit.scale*20)), "offset quantized to hardware pixel");
}

int main(int argc, char **argv) {
    QApplication app(argc, argv);
    QTemporaryDir settings;
    QSettings::setDefaultFormat(QSettings::IniFormat);
    QSettings::setPath(QSettings::IniFormat, QSettings::UserScope, settings.path());
    checkFit(-1, 1, 1, .5);
    checkFit(-5.75, 14.25, 1, 2.5);
    check(near(voltage::fit(-5.75,14.25,1).offset,-4.25), "negative offset moves measurable range upwards");
    checkFit(-10, 10, 10, 5);
    checkFit(29,31,1,5);
    checkFit(-.079,.081,1,.02);
    checkFit(-.0785,.0815,1,.04); // smallest span cannot fit between quantized offsets
    check(!voltage::fit(-1000,1000,1).valid, "unreachable voltage interval rejected");
    check(!voltage::fit(1,1,1).valid, "zero span rejected");
    check(!voltage::fit(0,1,0).valid, "invalid probe rejected");
    check(!voltage::fit(0,std::numeric_limits<double>::quiet_NaN(),1).valid, "nonfinite bounds rejected");

    DeviceState state;
    for (auto &ch : state.ch) { ch.disp=true; ch.scal=5; ch.prob=1; ch.known=(1<<DeviceState::FieldCount)-1; }
    state.trig.source=2; state.trig.level=-5.2;
    state.trig.known=(1<<DeviceState::TSour)|(1<<DeviceState::TLev);
    ControlDock dock;
    dock.setOnline(true); dock.setState(state);
    auto *opt=dock.findChild<QPushButton *>("voltageOptimize2");
    auto *reset=dock.findChild<QPushButton *>("voltageResetZoom2");
    check(opt && reset && opt->isEnabled(), "per-channel Optimize and reset buttons present");
    int requested=0, resetChannel=0;
    QObject::connect(&dock,&ControlDock::optimizeRequested,[&](int ch) { requested=ch; });
    QObject::connect(&dock,&ControlDock::resetZoomRequested,[&](int ch) { resetChannel=ch; });
    opt->click(); reset->click();
    check(requested==2 && resetChannel==2, "physical input IDs preserved in controls");
    dock.setOptimizePending(2,true); check(!opt->isEnabled(), "Optimize disabled while pending");
    dock.setOptimizePending(2,false); check(opt->isEnabled(), "Optimize re-enabled after completion");
    dock.setVoltageView(2,.1,50);
    auto *display=dock.findChild<QLabel *>("voltageDisplayScale2");
    check(display && !display->isHidden() && display->text().contains("50x"), "digital scale distinguished from hardware scale");
    dock.setVoltageView(2,5,1); check(display->isHidden(), "native display hides secondary scale");
    dock.setOnline(false); check(!opt->isEnabled() && reset->isEnabled(), "display reset works offline without enabling hardware writes");

    ScpiClient client;
    FramePump pump;
    pump.setClient(&client); pump.m_active=true; pump.m_state=state;
    int completions=0; bool successful=false;
    QObject::connect(&pump,&FramePump::voltageOptimized,[&](int ch,bool ok,double scale,double offset,const QString &,int baseline) {
        check(ch==2,"completion identifies physical input"); ++completions; successful=ok;
        if(ok) check(near(scale,2.5)&&near(offset,-4.25)&&baseline==123,"completion contains actual readback and device capture baseline");
    });
    pump.optimizeChannelVoltage(2,-5.75,14.25);
    check(pump.m_voltageOptimize[1].pending && completions==0,"sending settings does not imply confirmation");
    QStringList commands;
    for(const auto &task:client.m_queue) commands<<task.cmd;
    check(commands.size()==8,"one bounded settings/readback group queued");
    check(commands[0]=="WAV:SNAP"&&commands[1]=="WAV:SEQ?","fresh pre-change capture baseline precedes hardware writes");
    check(commands[2]=="CHAN2:SCAL 2.5" && commands[3]=="CHAN2:OFFS -4.25", "range precedes offset without stale-scale clamping");
    check(commands[4]=="TRIG:EDGE:LEV -5.2","reachable trigger volts preserved");
    for(const auto &command:commands) check(!command.startsWith("CHAN1")&&!command.startsWith("TIM:")&&command!="RUN"&&command!="SING","Optimize does not change other inputs/timebase/run state");
    auto response=[&](FramePump::Step step,const QString &text,unsigned token) {
        pump.onText((qint64(token)<<16)|(step<<8)|2,QString(),text);
    };
    unsigned token=pump.m_voltageOptimize[1].token;
    response(FramePump::SOptimizeBaseline,"123",token);
    response(FramePump::SOptimizeScale,"2.5",token);
    check(completions==0,"scale alone does not confirm optimization");
    response(FramePump::SOptimizeOffset,"-4.25",token);
    response(FramePump::SOptimizeDone,"-5.2",token);
    check(completions==1&&successful,"matching scale and offset readbacks confirm optimization");
    pump.optimizeChannelVoltage(2,-5.75,14.25);
    unsigned nextToken=pump.m_voltageOptimize[1].token;
    response(FramePump::SOptimizeBaseline,"999",token);
    check(pump.m_voltageOptimize[1].baselineSequence==-1,"old transaction cannot replace the capture baseline");
    response(FramePump::SOptimizeDone,"-5.2",token);
    check(completions==1,"stale completion cannot finish a later transaction");
    response(FramePump::SOptimizeBaseline,"124",nextToken);
    response(FramePump::SOptimizeScale,"5",nextToken);
    response(FramePump::SOptimizeOffset,"0",nextToken);
    response(FramePump::SOptimizeDone,"-5.2",nextToken);
    check(completions==2&&!successful,"refused settings do not clear display zoom");
    pump.optimizeChannelVoltage(2,-5.75,14.25);
    pump.onResynced();
    check(completions==3&&!successful&&!pump.m_voltageOptimize[1].pending,"resync reports failure instead of leaving controls pending");
    pump.optimizeChannelVoltage(2,-5.75,14.25);
    response(FramePump::SOptimizeBaseline,"NAN",pump.m_voltageOptimize[1].token);
    check(completions==4&&!successful&&!pump.m_voltageOptimize[1].pending,"unavailable capture baseline aborts optimization");
    for(const auto &task:client.m_queue) check(!task.key.startsWith("VOPT:"),"aborting baseline drops queued voltage writes");
    pump.stop();
    std::puts("PASS: voltage fit, controls, ordered settings, readback refusal and stale-response isolation");
}
