#include <QApplication>
#include <QSettings>
#include <QTemporaryDir>
#include <QTouchEvent>
#include <QMouseEvent>
#include <QtTest/qtesttouch.h>
#include <QtPlugin>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <limits>
#include "core/framepump.h"
#define private public
#define protected public
#include "ui/waveview.h"
#undef protected
#undef private
Q_IMPORT_PLUGIN(QWindowsIntegrationPlugin)

static void check(bool ok, const char *what) {
    if (!ok) { std::fprintf(stderr, "FAIL: %s\n", what); std::exit(1); }
}
static bool near(double a, double b) { return std::abs(a-b) < 1e-9 * qMax(1.0, qMax(std::abs(a), std::abs(b))); }
static double voltageAt(WaveView &view, int channel, double y) {
    double vdiv, offset;
    check(view.channelMap(channel, vdiv, offset), "channel mapping exists");
    const auto g = view.grid();
    return (g.y + g.h/2.0 - y) / (g.h/8.0) * vdiv - offset;
}
static WaveFrame fixture() {
    WaveFrame f; f.running = true; f.scal = .001; f.pos = 50;
    f.recT0 = -.05; f.recT1 = .05; f.recN = 101;
    for (int c = 0; c < 2; ++c) {
        auto &ch = f.ch[c]; ch.valid = true; ch.count = 101; ch.xinc = .001; ch.xorig = -.05;
        ch.vdiv = c ? 2 : 1; ch.offs = c ? 4 : -1; ch.yinc = ch.vdiv / kCodesPerDiv;
        for (int i = 0; i < ch.count; ++i) ch.v.append(float(std::sin(i*.1)));
    }
    return f;
}
int main(int argc, char **argv) {
    QApplication app(argc, argv);
    QTemporaryDir settings;
    QCoreApplication::setOrganizationName("ZoyiTest"); QCoreApplication::setApplicationName("TouchViewTest");
    QSettings::setDefaultFormat(QSettings::IniFormat);
    QSettings::setPath(QSettings::IniFormat, QSettings::UserScope, settings.path());
    WaveView view; view.resize(1000, 700);
    double lo = 0, hi = 0;
    check(!view.displayedVoltageBounds(0, lo, hi), "no voltage bounds before a frame");
    WaveFrame f = fixture(); view.setFrame(f);
    check(view.displayedVoltageBounds(0, lo, hi) && near(lo,-3) && near(hi,5), "initial bounds use acquisition scale and offset");
    check(view.displayedVoltageBounds(1, lo, hi) && near(lo,-12) && near(hi,4), "second channel has independent physical units");
    check(!view.displayedVoltageBounds(-1, lo, hi) && !view.displayedVoltageBounds(2, lo, hi), "invalid physical channels rejected");
    int hardware = 0, timeChanges = 0, voltageViews = 0;
    QObject::connect(&view, &WaveView::channelOffsetRequested, &view, [&](int,double){ ++hardware; });
    QObject::connect(&view, &WaveView::triggerLevelRequested, &view, [&](double){ ++hardware; });
    QObject::connect(&view, &WaveView::scaleChangeRequested, &view, [&](double){ ++timeChanges; });
    QObject::connect(&view, &WaveView::viewShiftRequested, &view, [&](double){ ++hardware; });
    QObject::connect(&view, &WaveView::verticalViewChanged, &view, [&]{ ++voltageViews; });
    const auto g = view.grid();
    const double centerY = g.y + g.h/2.0, anchorY = g.y + g.h*.7;
    const double anchor0 = voltageAt(view,0,anchorY), anchor1 = voltageAt(view,1,anchorY);
    view.beginTouchPair(QPointF(400,anchorY-50), QPointF(400,anchorY+50));
    view.updateTouchPair(QPointF(400,anchorY-100), QPointF(400,anchorY+100));
    check(near(view.verticalZoom(0),2) && near(view.verticalZoom(1),2), "fingers apart zoom voltage in");
    check(near(voltageAt(view,0,anchorY),anchor0) && near(voltageAt(view,1,anchorY),anchor1), "pinch anchor preserves voltage on both channels");
    check(timeChanges == 0 && hardware == 0, "vertical pinch never changes hardware or timebase");
    double zoomedLo, zoomedHi; view.displayedVoltageBounds(1, zoomedLo, zoomedHi);
    view.setFrame(f);
    view.displayedVoltageBounds(1,lo,hi);
    check(near(lo,zoomedLo) && near(hi,zoomedHi), "incoming live frames preserve local voltage view");
    check(view.frame().ch[1].v == f.ch[1].v && view.frame().ch[1].vdiv == 2 && view.frame().ch[1].offs == 4,
          "local magnification leaves samples and hardware metadata unchanged");
    const int stableViews = voltageViews;
    view.updateTouchPair(QPointF(400,anchorY-100), QPointF(400,anchorY+100));
    check(near(view.verticalZoom(1),2) && voltageViews == stableViews, "stationary fingers do not keep zooming");
    view.updateTouchPair(QPointF(400,anchorY-80), QPointF(400,anchorY+120));
    check(near(voltageAt(view,0,anchorY+20),anchor0), "two-finger translation follows the same voltage");
    view.updateTouchPair(QPointF(400,anchorY-30), QPointF(400,anchorY+70));
    check(near(view.verticalZoom(1),1), "fingers together zoom voltage out");
    check(near(voltageAt(view,1,anchorY+20),anchor1), "translation remains anchored while zooming out");
    view.finishTouch();
    check(hardware == 0 && timeChanges == 0, "finishing a vertical-only gesture emits no acquisition commands");

    view.resetVerticalView();
    view.beginTouchPair(QPointF(300,centerY),QPointF(500,centerY));
    view.m_wheelStep.invalidate();
    view.updateTouchPair(QPointF(200,centerY),QPointF(600,centerY));
    check(timeChanges == 1 && near(view.m_span,.005), "horizontal fingers apart keep familiar timebase zoom-in");
    check(near(view.verticalZoom(0),1), "horizontal pinch does not scale voltage");
    view.m_wheelStep.invalidate();
    view.updateTouchPair(QPointF(200,centerY),QPointF(600,centerY));
    check(timeChanges == 1, "horizontal zoom does not consume stale scale while fingers stationary");
    view.updateTouchPair(QPointF(300,centerY),QPointF(500,centerY));
    check(timeChanges == 2 && near(view.m_span,.01), "horizontal fingers together reverse direction immediately");
    view.finishTouch();

    view.beginTouchPair(QPointF(300,200),QPointF(400,300));
    view.m_wheelStep.invalidate();
    view.updateTouchPair(QPointF(250,150),QPointF(450,350));
    check(near(view.verticalZoom(0),2) && timeChanges == 3, "diagonal pinch zooms both axes");
    view.finishTouch();
    view.resetVerticalView(0);
    check(!view.hasVerticalView(0) && view.hasVerticalView(1) && near(view.verticalZoom(1),2), "Optimize can reset only its channel");
    view.resetVerticalView();
    check(!view.hasVerticalView() && near(view.verticalZoom(1),1), "reset restores original mapping");

    view.verticalGesture(2,centerY,centerY);
    view.setTrigger(2,-4,true);
    double triggerY; check(view.trigY(g,triggerY), "trigger level has a view position");
    check(near(voltageAt(view,1,triggerY),-4), "trigger overlay uses transformed voltage scale");
    view.setCursorChannel(1); view.setCursorMode(2);
    check(near(view.m_curV[0],voltageAt(view,1,g.y+g.h*.25)), "level cursor initialization uses transformed voltage");
    view.m_curDrag = 2;
    const QPointF cursorPoint(450,g.y+g.h*.6);
    QMouseEvent cursorMove(QEvent::MouseMove,cursorPoint,cursorPoint,Qt::NoButton,Qt::LeftButton,Qt::NoModifier);
    view.mouseMoveEvent(&cursorMove);
    check(near(view.m_curV[0],voltageAt(view,1,cursorPoint.toPoint().y())), "cursor dragging reads voltage from effective display mapping");
    view.m_curDrag = -1;
    view.phosKeySave();
    check(view.phosKeyMatches(), "persistence baseline key matches");
    view.verticalGesture(1,centerY,centerY+30);
    check(!view.phosKeyMatches(), "voltage view movement invalidates old persistence pixels");
    const double sampleVoltage = voltageAt(view,0,centerY);
    view.m_touchSequence = true;
    QMouseEvent press(QEvent::MouseButtonPress,QPointF(450,centerY),QPointF(450,centerY),Qt::LeftButton,Qt::LeftButton,Qt::NoModifier);
    view.mousePressEvent(&press);
    QMouseEvent move(QEvent::MouseMove,QPointF(450,centerY+40),QPointF(450,centerY+40),Qt::NoButton,Qt::LeftButton,Qt::NoModifier);
    view.mouseMoveEvent(&move);
    check(near(voltageAt(view,0,centerY+40),sampleVoltage), "single finger pans voltage after zoom");
    view.finishTouch();

    const double beforeInvalid = view.verticalZoom(0);
    view.verticalGesture(std::numeric_limits<double>::quiet_NaN(),centerY,centerY);
    view.verticalGesture(-2,centerY,centerY);
    check(view.verticalZoom(0) == beforeInvalid, "invalid pinch scale rejected");
    view.verticalGesture(1e200,centerY,centerY);
    check(near(view.verticalZoom(0),256) && view.displayedVoltageBounds(0,lo,hi), "zoom-in bound stays finite");
    view.verticalGesture(1e-200,centerY,centerY);
    check(near(view.verticalZoom(0),.05) && view.displayedVoltageBounds(0,lo,hi), "zoom-out bound stays finite");
    view.beginTouchPair(QPointF(400,300),QPointF(400,300));
    view.updateTouchPair(QPointF(400,300),QPointF(400,301));
    check(view.displayedVoltageBounds(0,lo,hi), "coincident contacts cannot corrupt view");
    QTouchEvent cancel(QEvent::TouchCancel);
    view.event(&cancel);
    check(!view.m_touchPair && !view.m_touchSequence && !view.m_dragging, "touch cancellation clears interaction state");
    view.resetVerticalView();
    f.running = false; f.full = true; view.setRecord(f);
    view.verticalGesture(3,anchorY,anchorY);
    check(near(view.verticalZoom(0),3) && view.record().ch[0].v == f.ch[0].v, "held deep record supports local voltage zoom without changing raw data");
    // Send real Qt touch sequences through the widget dispatcher as well as
    // testing the mapping math. The window is never mapped onto the desktop.
    WaveView touchView; touchView.resize(1000,700);
    touchView.setAttribute(Qt::WA_DontShowOnScreen);
    touchView.setFrame(fixture()); touchView.show();
    QCoreApplication::processEvents();
    auto *device = QTest::createTouchDevice();
    auto touches = QTest::touchEvent(&touchView,device,false);
    touches.press(31,QPoint(400,250)).commit();
    check(touchView.m_touchSequence && touchView.m_touchSingle, "Qt touch begin accepted without synthetic mouse duplication");
    touches.stationary(31).press(77,QPoint(400,450)).commit();
    check(touchView.m_touchPair && !touchView.m_touchSingle, "second touch changes pan to pinch");
    touches.move(31,QPoint(400,150)).move(77,QPoint(400,550)).commit();
    check(near(touchView.verticalZoom(0),2), "actual Qt touch update zooms voltage correctly");
    touches.stationary(31).stationary(77).commit();
    check(near(touchView.verticalZoom(0),2), "actual stationary touch update preserves magnification");
    touches.release(31,QPoint(400,150)).stationary(77).commit();
    touches.stationary(77).press(99,QPoint(400,600)).commit();
    check(near(touchView.verticalZoom(0),2), "replacement finger reanchors without a jump");
    touches.stationary(77).move(99,QPoint(400,650)).commit();
    check(near(touchView.verticalZoom(0),4), "replacement pair tracks new point identities");
    touches.release(77,QPoint(400,550)).release(99,QPoint(400,650)).commit();
    check(!touchView.m_touchSequence && !touchView.m_touchPair, "Qt release ends gesture cleanly");
    touchView.hide();
    std::puts("PASS: voltage pinch direction, anchor, pan, incoming frames, raw fidelity, horizontal regression, stopped view, cursors/trigger, per-channel reset, persistence, invalid input and cancellation");
    return 0;
}
