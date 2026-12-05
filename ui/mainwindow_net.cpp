#include "mainwindow.h"
#include "netscannerpanel.h"
#include "analysispanel.h"
#include "controldock.h"
#include "measbar.h"
#include "dmmpanel.h"
#include "genpanel.h"
#include "menupanel.h"
#include "calwizard.h"
#include <QDockWidget>
#include <QScreen>
#include <QGuiApplication>
#include <QTimer>
#include <QComboBox>
#include <QPushButton>
#include <QCheckBox>
#include <QAction>
#include <QDir>
#include <QFileInfo>
#include <QStandardPaths>
#include <QDateTime>
#include <QUuid>

void MainWindow::buildNetPanel() {
    m_netDock=new QDockWidget(tr("NET scanner — 24h live PC monitor"),this);
    m_netDock->setObjectName(QStringLiteral("netScannerDock"));
    m_net=new NetScannerPanel(m_netDock);m_netDock->setWidget(m_net);
    addDockWidget(Qt::RightDockWidgetArea,m_netDock);m_netDock->hide();
    connect(m_net,&NetScannerPanel::startRequested,this,&MainWindow::startNet);
    connect(m_net,&NetScannerPanel::stopRequested,this,&MainWindow::stopNet);
    connect(m_net,&NetScannerPanel::sessionFinished,this,&MainWindow::finishNet);
}
void MainWindow::showNetPanel() {
    m_netDock->show();m_netDock->raise();
    QTimer::singleShot(0,this,[this]{
        if(!m_netDock->isVisible())return;
        if(m_netDock->width()<680||m_netDock->height()<600){
            QScreen *s=screen();if(!s)s=QGuiApplication::primaryScreen();
            const QRect available=s?s->availableGeometry().adjusted(12,12,-12,-12):QRect(0,0,1050,800);
            m_netDock->setFloating(true);
            const QSize decoration=m_netDock->frameGeometry().size()-m_netDock->size();
            m_netDock->resize(qMin(1050,available.width()-decoration.width()),qMin(800,available.height()-decoration.height()));
            m_netDock->move(available.topLeft());
        }
        m_netDock->raise();if(m_netDock->isFloating())m_netDock->activateWindow();
    });
}
void MainWindow::startNet(bool synthetic) {
    if(m_netActive||m_plcLiveActive||m_plcReplayActive){m_net->setStatus(tr("Stop the active PLC / HLC or NET session first."));return;}
    if(!synthetic&&(!m_online||m_port.isEmpty()||m_meterMode!=QStringLiteral("SCOP"))){m_net->setStatus(tr("Connect the scope in OSC mode first; exit the native NET panel before starting USB monitoring."));return;}
    if(!synthetic&&(m_modeSwitching||m_leaving||m_voltageOptimization[0].pending||m_voltageOptimization[1].pending||(m_cal&&(m_cal->isVisible()||m_cal->restoring())))){
        m_net->setStatus(tr("Finish calibration, Optimize or the mode change before starting NET."));return;
    }
    const QString appDir=QCoreApplication::applicationDirPath();
    if(!QFileInfo::exists(QDir(appDir).filePath(QStringLiteral("net_scanner/live_session.py")))){m_net->setStatus(tr("NET backend missing. Keep the net_scanner folder beside zoyi_gui.exe."));return;}
    const QString parent=QDir(QStandardPaths::writableLocation(QStandardPaths::DocumentsLocation)).filePath(QStringLiteral("Zoyi NET sessions"));
    if(!QDir().mkpath(parent)){m_net->setStatus(tr("Cannot create the NET sessions folder."));return;}
    const QString output=QDir(parent).filePath(QStringLiteral("%1_%2_%3").arg(synthetic?QStringLiteral("synthetic"):QStringLiteral("live"),QDateTime::currentDateTimeUtc().toString(QStringLiteral("yyyyMMdd_HHmmss_zzz")),QUuid::createUuid().toString(QUuid::Id128).left(8)));
    QStringList args{QStringLiteral("-u"),QStringLiteral("-m"),QStringLiteral("net_scanner.live_session"),QStringLiteral("--channel"),QString::number(m_net->channel()),QStringLiteral("--output-dir"),output,QStringLiteral("--duration"),QStringLiteral("86400"),QStringLiteral("--voltage-factor"),QString::number(m_net->voltageFactor(),'g',12)};
    if(synthetic)args<<QStringLiteral("--demo");else args<<QStringLiteral("--port")<<m_port;
    beginNet(QStringLiteral("python"),args,m_port,synthetic,output);
}
void MainWindow::beginNet(const QString &program,const QStringList &args,const QString &port,bool synthetic,const QString &output) {
    if(m_netActive||m_plcLiveActive||m_plcReplayActive)return;
    m_netActive=true;m_netSerial=!synthetic;m_netWaiting=!synthetic;m_netCloseAfter=false;
    m_netReconnect=m_online;m_netPort=port;m_netProgram=program;m_netArguments=args;m_netWorkingDirectory=QCoreApplication::applicationDirPath();
    m_net->prepare(synthetic,output);m_plcNext->setChecked(false);m_plcContinuous->setChecked(false);
    if(synthetic){updatePlcLiveControls();updateNetControls();m_net->launch(program,args,m_netWorkingDirectory);return;}
    m_userClose=true;m_online=false;m_reTimer->stop();m_modeTimer->stop();m_capTimer->stop();m_modePoll->stop();
    m_dmm->setActive(false);m_gen->setActive(false);m_controls->setOnline(false);m_horiz->setOnline(false);m_meas->setOnline(false);m_analysis->setActive(false);m_menus->setActive(false);m_mode->setEnabled(false);
    updatePlcLiveControls();updateNetControls();m_net->setStatus(tr("Releasing %1 for NET raw-sample acquisition…").arg(port));
    emit wantPumpStop();emit wantClose();
}
void MainWindow::updateNetControls(){
    if(!m_net)return;
    m_net->setAvailable(!m_plcLiveActive&&!m_plcReplayActive);
    if(m_netActive&&m_netSerial){m_connect->setEnabled(false);m_ports->setEnabled(false);m_refresh->setEnabled(false);m_autoReAct->setEnabled(false);m_parAct->setEnabled(false);m_mode->setEnabled(false);setChipState(QStringLiteral("wait"),tr("NET LIVE"));setLinkChip(QStringLiteral("#fbbf24"),tr("%1: NET monitor").arg(m_netPort));}
}
void MainWindow::stopNet(){if(m_netActive)m_net->stop();}
void MainWindow::finishNet(bool restored){
    if(!m_netActive)return;
    const bool serial=m_netSerial,reconnect=m_netReconnect;m_netActive=m_netWaiting=m_netSerial=false;
    updatePlcLiveControls();updateNetControls();
    if(serial){setChipState(QStringLiteral("stop"),tr("OFFLINE"));setLinkChip(QStringLiteral("#64748b"),tr("not connected"));}
    if(m_netCloseAfter)QTimer::singleShot(0,this,&QWidget::close);
    else if(serial&&restored&&reconnect){m_userClose=false;emit wantOpen(m_netPort);}
}
