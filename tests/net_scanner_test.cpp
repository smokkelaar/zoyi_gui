#include <QApplication>
#include <QSettings>
#include <QTemporaryDir>
#include <QJsonDocument>
#include <QJsonObject>
#include <QJsonArray>
#include <QProcess>
#include <QTableWidget>
#include <QTabWidget>
#include <QComboBox>
#include <QLabel>
#include <QPlainTextEdit>
#include <QPushButton>
#include <QTimer>
#include <QDockWidget>
#include <QFile>
#include <QDir>
#include <QThread>
#include <QElapsedTimer>
#include <QTouchEvent>
#include <QtTest/qtesttouch.h>
#include <QtPlugin>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include "core/mcpserver.h"
#include "core/framepump.h"
#include "core/scpiclient.h"
#include "ui/theme.h"
#define private public
#include "ui/netscannerpanel.h"
#include "ui/mainwindow.h"
#undef private
Q_IMPORT_PLUGIN(QWindowsIntegrationPlugin)
static void check(bool ok,const char *what){if(!ok){std::fprintf(stderr,"FAIL: %s\n",what);std::exit(1);}}
template<class P>static bool until(P predicate,int timeout=5000){QElapsedTimer t;t.start();while(!predicate()&&t.elapsed()<timeout){QCoreApplication::processEvents(QEventLoop::AllEvents,20);QThread::msleep(2);}return predicate();}
static QJsonObject result(){QJsonArray f,spectra;for(int m=0;m<3;++m){QJsonArray y;for(int i=0;i<256;++i){const double hz=i*10./255;if(!m)f.append(hz);y.append((m+1)*.001*std::exp(-std::pow((hz-3.5)/.08,2)));}spectra.append(y);}return{{"valid",true},{"flags",32},{"rms_volts",230.12},{"fundamental_hz",49.999},{"duration_seconds",20},{"resolution_hz",.075},{"band_rms",QJsonArray{.001,.002,.003}},{"peak_hz",QJsonArray{3.5,3.5,3.5}},{"spectra",spectra},{"frequencies_hz",f}};}
static QJsonObject measurement(){return{{"type","measurement"},{"result",result()},{"summary",QJsonObject{{"elapsed_s",20},{"coverage_pct",99.5},{"gaps",0},{"rows",1}}},{"synthetic",true},{"voltage_factor",1}};}
static QJsonObject row(double seconds,bool valid=true){auto r=result();r.remove("spectra");r.remove("frequencies_hz");r["elapsed_s"]=seconds;r["utc"]="2026-12-05T12:34:56.123Z";if(!valid){r["valid"]=false;r["flags"]=65536;r["band_rms"]=QJsonArray{QJsonValue(),QJsonValue(),QJsonValue()};}return{{"type","row"},{"row",r},{"synthetic",true}};}
int main(int argc,char **argv){
    QApplication app(argc,argv);QApplication::setFont(theme::sansFont());app.setStyleSheet(theme::stylesheet());QTemporaryDir temp;
    QCoreApplication::setOrganizationName("ZoyiTest");QCoreApplication::setApplicationName("NetScannerTest");QSettings::setDefaultFormat(QSettings::IniFormat);QSettings::setPath(QSettings::IniFormat,QSettings::UserScope,temp.path());
    NetScannerPanel panel;panel.setAttribute(Qt::WA_DontShowOnScreen);panel.resize(1000,760);panel.show();panel.prepare(true,temp.path());
    const auto bytes=QJsonDocument(measurement()).toJson(QJsonDocument::Compact)+'\n';panel.readEvents(bytes.left(17));check(panel.m_latest.isEmpty(),"fragment waits for full JSON line");panel.readEvents(bytes.mid(17));
    check(panel.m_spectrum->m_y.size()==256,"all 256 spectrum bins reach display");check(panel.m_status->text().startsWith("SYNTHETIC DEMO"),"demo label stays explicit");
    check(panel.m_quality->text().contains("Timing unverified"),"quality flag shown");check(panel.m_spectrum->m_fullY<.002,"sub-millivolt-scale plot has useful autoscale");
    panel.checkStale(5001);check(panel.m_stale&&panel.m_spectrum->m_y.isEmpty()&&panel.m_live->text().contains("STALE"),"blocked USB removes live values after five seconds");
    panel.handleEvent(measurement());check(!panel.m_stale&&panel.m_spectrum->m_y.size()==256,"new capture clears stale state");
    check(NetScannerPanel::quality(524288,true).contains("Repeated frame"),"duplicate samples are not labelled valid");
    panel.m_spectrum->zoom(2,QPointF(300,120));const double narrow=panel.m_spectrum->visibleWidth();check(narrow<10,"spread direction zooms in");panel.handleEvent(measurement());check(panel.m_spectrum->visibleWidth()==narrow,"live update preserves inspection zoom");panel.m_spectrum->zoom(.5,QPointF(300,120));check(panel.m_spectrum->visibleWidth()>narrow,"pinch together zooms out");
    panel.handleEvent(row(20));panel.handleEvent(row(40,false));panel.handleEvent(row(60));check(until([&]{return panel.m_trend->m_y.size()==3;}),"coalesced trend refresh completes");
    check(std::isnan(panel.m_trend->m_y[1]),"invalid row is gap, never zero");panel.m_history->selectRow(0);panel.handleEvent(row(80));check(panel.m_history->currentRow()==0,"incoming rows preserve selected history");
    check(panel.m_details->toPlainText().contains("elapsed_s"),"selected row exposes stable detail metadata");
    panel.m_metric->setCurrentIndex(1);check(panel.m_spectrum->m_unit=="mHz","FM units distinct from AM percent");
    panel.readEvents("not-json\n");panel.readEvents(QByteArray(1024*1024+1,'x'));panel.readEvents("\n"+bytes);check(panel.m_buffer.isEmpty()&&panel.m_latest.value("valid").toBool(),"oversized/malformed events recover at newline");
    QElapsedTimer bulk;bulk.start();panel.m_history->setUpdatesEnabled(false);for(int seconds=100;seconds<=86400;seconds+=20)panel.handleEvent(row(seconds));panel.m_history->setUpdatesEnabled(true);
    check(panel.m_rows.size()==4320&&panel.m_history->rowCount()==4320,"24-hour history bounded and complete");check(panel.m_history->currentRow()==0,"bulk history keeps selection");
    check(until([&]{return panel.m_trend->m_y.size()==4320;}),"bulk rows produce one complete trend");
    panel.handleEvent(row(86420));panel.handleEvent(row(86440));check(panel.m_rows.size()<=4321,"history cap prevents unbounded growth");
    std::printf("24h 4320-row ingestion: %lld ms\n",static_cast<long long>(bulk.elapsed()));
    panel.m_metric->setCurrentIndex(0);panel.m_spectrum->resetView();panel.grab().save("build/plc-poc/net-panel-test.png");
    panel.m_tabs->setCurrentIndex(1);QCoreApplication::processEvents();panel.grab().save("build/plc-poc/net-trend-test.png");panel.cancelPending();panel.hide();
    const QString realOutput=temp.filePath("real-demo");panel.prepare(true,realOutput);
    panel.launch("python",{"-u","-m","net_scanner.live_session","--demo","--duration","3","--output-dir",realOutput},QDir::currentPath());
    check(until([&]{return !panel.active();},10000),"actual Python DSP demo finishes through Qt process");
    check(panel.m_latest.value("valid").toBool()&&panel.m_rows.size()==1,"actual worker measurement and final row parse correctly");
    check(QFileInfo::exists(QDir(realOutput).filePath("measurements.csv")),"actual worker creates PC CSV");
    check(panel.m_status->text().startsWith("SYNTHETIC DEMO"),"real demo retains synthetic provenance after stop");
    panel.show();panel.m_tabs->setCurrentIndex(0);panel.grab().save("build/plc-poc/net-backend-demo.png");panel.hide();
    panel.prepare(true,temp.path());panel.launch("python",{"-c","raise ImportError('missing test dependency')"},QDir::currentPath());
    check(until([&]{return !panel.active();}),"dependency failure releases demo controls");
    check(panel.m_failed&&panel.m_status->text().contains("backend failed"),"import failure is explicit instead of remaining Preparing");
    NetPlot touch;touch.resize(800,400);touch.setAttribute(Qt::WA_DontShowOnScreen);touch.show();touch.setTrace({0,3.5,10},{0,.001,0},"V");
    auto *device=QTest::createTouchDevice();auto sequence=QTest::touchEvent(&touch,device,false);
    sequence.press(1,QPoint(300,180)).press(2,QPoint(500,180)).commit();sequence.move(1,QPoint(200,180)).move(2,QPoint(600,180)).commit();
    check(touch.visibleWidth()<10,"real Qt touch fingers apart zoom in");const double held=touch.visibleWidth();sequence.move(1,QPoint(200,180)).move(2,QPoint(600,180)).commit();check(touch.visibleWidth()==held,"stationary fingers do not drift");
    sequence.move(1,QPoint(300,180)).move(2,QPoint(500,180)).commit();check(touch.visibleWidth()>held,"real Qt touch fingers together zoom out");sequence.release(1,QPoint(300,180)).release(2,QPoint(500,180)).commit();touch.hide();
    MainWindow window;window.m_userClose=true;window.m_reTimer->stop();QObject::disconnect(&window,nullptr,window.m_client,nullptr);window.setAttribute(Qt::WA_DontShowOnScreen);window.m_netDock->setAttribute(Qt::WA_DontShowOnScreen);
    int opens=0,closes=0;QString port;QObject::connect(&window,&MainWindow::wantOpen,&window,[&](QString p){++opens;port=p;});QObject::connect(&window,&MainWindow::wantClose,&window,[&]{++closes;});
    QFile fake(temp.filePath("net_fake.py"));check(fake.open(QIODevice::WriteOnly),"create fake backend");fake.write("import json,sys,time\nprint(json.dumps({'type':'status','message':'READY'}),flush=True)\nassert sys.stdin.readline().strip()=='stop'\nprint(json.dumps({'type':'stopped','restored':'fail' not in sys.argv,'failed':False}),flush=True)\ntime.sleep(.1)\n");fake.close();
    window.m_online=true;window.beginNet("python",{"-u",fake.fileName()},"COM_TEST",false,temp.path());
    check(window.m_netWaiting&&window.m_net->m_process->state()==QProcess::NotRunning&&closes==1,"backend waits for prior serial owner close");window.autoConnect();window.toggleConnect();check(opens==0,"ordinary connection cannot race NET ownership");
    window.beginPlcReplay("python",{});check(!window.m_plcReplayActive,"NET excludes PLC replay");window.onClosed();check(until([&]{return window.m_net->m_status->text()=="READY";}),"fake backend receives serial handoff");
    window.stopNet();check(until([&]{return window.m_net->m_sawStopped;}),"STOP reaches backend");check(window.m_netActive&&opens==0,"restored message alone does not release process ownership");check(until([&]{return !window.m_netActive;}),"process exit releases ownership");check(opens==1&&port=="COM_TEST","confirmed restore reconnects exact port");
    window.m_online=true;window.beginNet("python",{"-u",fake.fileName(),"fail"},"COM_TEST",false,temp.path());window.onClosed();check(until([&]{return window.m_net->m_status->text()=="READY";}),"second fake session starts");window.stopNet();check(until([&]{return !window.m_netActive;}),"failed restore terminates session");check(opens==1&&window.m_userClose,"failed restore blocks automatic reconnect");
    window.m_online=true;window.beginNet("python",{"-u",fake.fileName()},"COM_TEST",false,temp.path());window.stopNet();window.onClosed();check(!window.m_netActive&&opens==2,"stop during pending handoff never launches backend");
    window.m_online=true;const int oldCloses=closes;window.beginNet("python",{"-u",fake.fileName()},"COM_TEST",true,temp.path());check(until([&]{return window.m_net->m_status->text().endsWith("READY");}),"demo starts without hardware handoff");check(window.m_online&&closes==oldCloses,"demo never closes USB");window.stopNet();check(until([&]{return !window.m_netActive;}),"demo stops");check(opens==2,"demo never reconnects USB");
    window.m_userClose=true;window.m_reTimer->stop();
    std::puts("PASS: native NET UI JSON framing, units, 24h bounded history, gaps, touch direction, ownership handoff, restore, failed restore, cancellation, demo without hardware");return 0;
}
