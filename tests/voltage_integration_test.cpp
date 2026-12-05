#include <QApplication>
#include <QElapsedTimer>
#include <QPushButton>
#include <QSettings>
#include <QTemporaryDir>
#include <QThread>
#include <QTimer>
#include <QtPlugin>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <limits>
#include "core/framepump.h"
#include "core/scpiclient.h"
#include "ui/controldock.h"
#define private public
#include "ui/mainwindow.h"
#include "ui/waveview.h"
#undef private
Q_IMPORT_PLUGIN(QWindowsIntegrationPlugin)

static void check(bool value, const char *what) {
    if (!value) { std::fprintf(stderr,"FAIL: %s\n",what); std::exit(1); }
}
template<class Predicate> static bool until(Predicate predicate) {
    QElapsedTimer clock; clock.start();
    while(!predicate() && clock.elapsed()<3000) {
        QCoreApplication::processEvents(QEventLoop::AllEvents,20);
        QThread::msleep(1);
    }
    return predicate();
}
static WaveFrame fixture(int sequence, bool running=true) {
    WaveFrame f; f.seq=sequence; f.running=running; f.full=!running; f.scal=.001;
    f.pos=50; f.recT0=-.05; f.recT1=.05; f.recN=101;
    for(auto &ch:f.ch) {
        ch.valid=true; ch.count=101; ch.xinc=.001; ch.xorig=-.05;
        ch.vdiv=5; ch.yinc=5/kCodesPerDiv;
        for(int i=0;i<101;++i) ch.v.append(float(std::sin(i*.1)));
    }
    return f;
}

int main(int argc,char **argv) {
    QApplication app(argc,argv);
    QTemporaryDir settings;
    QCoreApplication::setOrganizationName("ZoyiTest");
    QCoreApplication::setApplicationName("VoltageIntegrationTest");
    QSettings::setDefaultFormat(QSettings::IniFormat);
    QSettings::setPath(QSettings::IniFormat,QSettings::UserScope,settings.path());
    MainWindow window;
    window.m_userClose=true;
    window.m_reTimer->stop();
    // Keep the real queued pump->UI signal wiring, but never send a command
    // or connect to a device. The worker emits only synthetic test replies.
    QObject::disconnect(&window,nullptr,window.m_client,nullptr);
    QObject::disconnect(&window,nullptr,window.m_pump,nullptr);
    QObject::disconnect(window.m_view,nullptr,window.m_pump,nullptr);
    window.setAttribute(Qt::WA_DontShowOnScreen);
    window.m_view->resize(900,600);
    window.m_online=true; window.m_meterMode="SCOP"; window.m_acqRunning=true;
    DeviceState state;
    for(auto &ch:state.ch) { ch.disp=true; ch.scal=5; ch.prob=1; ch.known=(1<<DeviceState::FieldCount)-1; }
    window.m_controls->setOnline(true); window.m_controls->setState(state);
    int armCount=0,requestCount=0,lastChannel=0;
    double requestedLow=0,requestedHigh=0;
    QObject::connect(&window,&MainWindow::wantArm,[&]{++armCount;});
    QObject::connect(&window,&MainWindow::wantVoltageOptimization,[&](int ch,double low,double high) {
        ++requestCount; lastChannel=ch; requestedLow=low; requestedHigh=high;
    });
    auto publish=[&](WaveFrame frame) {
        QMetaObject::invokeMethod(window.m_pump,[pump=window.m_pump,frame] {
            if(frame.full) emit pump->record(frame); else emit pump->frame(frame);
        },Qt::QueuedConnection);
        check(until([&]{return window.m_view->hasFrame() && window.m_view->frame().seq==frame.seq;}),"synthetic acquisition reaches real view");
    };
    auto confirm=[&](int ch,bool success,double scale=2.5,double offset=0.0,int baseline=-1) {
        if(baseline<0&&success) baseline=window.m_view->frame().seq;
        QMetaObject::invokeMethod(window.m_pump,[pump=window.m_pump,ch,success,scale,offset,baseline] {
            emit pump->voltageOptimized(ch,success,scale,offset,QStringLiteral("test readback"),baseline);
        },Qt::QueuedConnection);
        check(until([&]{return success ? window.m_voltageOptimization[ch-1].confirmed
                                      : !window.m_voltageOptimization[ch-1].pending;}),"readback completion reaches MainWindow");
    };
    auto zoomBoth=[&] {
        window.m_view->resetVerticalView();
        const auto grid=window.m_view->grid();
        const double middle=grid.y+grid.h/2.0;
        window.m_view->verticalGesture(2,middle,middle);
        check(window.m_view->verticalZoom(0)==2 && window.m_view->verticalZoom(1)==2,"fixture has independent per-channel display zoom");
    };

    publish(fixture(100)); zoomBoth();
    window.requestVoltageOptimization(2);
    check(requestCount==1&&lastChannel==2&&std::abs(requestedLow+10)<1e-8&&std::abs(requestedHigh-10)<1e-8,"Optimize sends selected physical channel and visible voltage bounds");
    check(window.m_voltageOptimization[1].pending,"Optimize enters pending state");
    window.requestVoltageOptimization(1);
    check(requestCount==1&&!window.m_voltageOptimization[0].pending,"a second channel cannot race the pending hardware transaction");
    confirm(2,false);
    check(window.m_view->verticalZoom(1)==2&&!window.m_voltageOptimization[1].deadline->isActive(),"failure preserves display zoom and clears deadline");

    window.requestVoltageOptimization(2); confirm(2,true);
    check(armCount==0,"running optimization never arms or restarts acquisition");
    auto old=fixture(100); old.ch[1].vdiv=2.5; publish(old);
    check(window.m_voltageOptimization[1].pending&&window.m_view->verticalZoom(1)==2,"matching settings on old sequence cannot clear zoom");
    auto mismatch=fixture(101); mismatch.ch[1].vdiv=4; publish(mismatch);
    check(window.m_voltageOptimization[1].pending,"new sequence with wrong range cannot clear zoom");
    auto calibrated=fixture(102); calibrated.ch[1].vdiv=2.5416666667; publish(calibrated);
    check(!window.m_voltageOptimization[1].pending&&window.m_view->verticalZoom(1)==1,"new capture accepts calibrated PRE scale and clears selected zoom");
    check(window.m_view->verticalZoom(0)==2,"other channel retains its display zoom");

    window.m_acqRunning=false; publish(fixture(200,false)); zoomBoth();
    window.requestVoltageOptimization(1); confirm(1,true,2.5,0,201);
    check(armCount==1,"held trace requests exactly one single acquisition after confirmation");
    QMetaObject::invokeMethod(window.m_pump,[pump=window.m_pump] {
        emit pump->voltageOptimized(1,true,2.5,0,QStringLiteral("duplicate readback"),201);
    },Qt::BlockingQueuedConnection);
    QCoreApplication::processEvents();
    check(armCount==1,"duplicate confirmation cannot arm a second acquisition");
    auto held=fixture(200,false); held.ch[0].vdiv=2.5; publish(held);
    check(window.m_voltageOptimization[0].pending&&window.m_view->verticalZoom(0)==2,"reprojected held record cannot imply newly sampled detail");
    auto older=fixture(199,false); older.ch[0].vdiv=2.5; publish(older);
    check(window.m_voltageOptimization[0].pending,"late older record cannot count as a fresh acquisition");
    auto staleLatest=fixture(201,false); staleLatest.ch[0].vdiv=2.5; publish(staleLatest);
    check(window.m_voltageOptimization[0].pending,"device baseline rejects a pre-change record newer than the displayed record");
    auto invalid=fixture(202,false); invalid.ch[0].vdiv=std::numeric_limits<double>::quiet_NaN(); publish(invalid);
    check(window.m_voltageOptimization[0].pending,"nonfinite PRE cannot confirm matching range");
    auto heldNew=fixture(203,false); heldNew.ch[0].vdiv=2.62; publish(heldNew);
    check(!window.m_voltageOptimization[0].pending&&window.m_view->verticalZoom(0)==1,"fresh held acquisition accepts less than five percent calibration variation");
    check(window.m_view->verticalZoom(1)==2&&armCount==1,"held completion resets only selected channel without repeat arming");

    window.m_acqRunning=true; publish(fixture(300)); zoomBoth();
    window.requestVoltageOptimization(2);
    window.m_voltageOptimization[1].deadline->start(1);
    check(until([&]{return !window.m_voltageOptimization[1].pending;}),"pending operation has a finite UI deadline");
    check(window.m_view->verticalZoom(1)==2,"timeout retains display zoom");
    window.requestVoltageOptimization(2);
    window.onClosed();
    check(!window.m_voltageOptimization[1].pending&&!window.m_voltageOptimization[1].deadline->isActive(),"disconnect cancels pending optimization");
    check(window.m_view->verticalZoom(1)==2,"disconnect does not discard local view");
    QMetaObject::invokeMethod(window.m_pump,[pump=window.m_pump] {
        emit pump->voltageOptimized(2,true,2.5,0,QStringLiteral("late completion"));
    },Qt::BlockingQueuedConnection);
    QCoreApplication::processEvents();
    check(!window.m_voltageOptimization[1].pending&&armCount==1,"late completion after disconnect cannot revive or arm operation");
    std::puts("PASS: MainWindow Optimize lifecycle, calibrated fresh records, channel isolation, failure and disconnect");
}
