#include "mainwindow.h"
#include "theme.h"

#include "core/framepump.h"
#include "core/version.h"
#include "core/scpiclient.h"
#include "controldock.h"
#include "dmmpanel.h"
#include "genpanel.h"
#include "analysispanel.h"
#include "menupanel.h"
#include "calwizard.h"
#include "measbar.h"
#include "overview.h"
#include "waveview.h"

#include <QCheckBox>
#include <QClipboard>
#include <QCloseEvent>
#include <QComboBox>
#include <QDateTime>
#include <QDataStream>
#include <QDialog>
#include <QDir>
#include <QDockWidget>
#include <QFile>
#include <QFileDialog>
#include <QSaveFile>
#include <QJsonDocument>
#include <QJsonObject>
#include <QDesktopServices>
#include <QUrl>
#include <QUuid>
#include <QFormLayout>
#include <QMenu>
#include <QSettings>
#include <QStackedWidget>
#include <QTextStream>
#include <QTextCursor>
#include <QGuiApplication>
#include <QImage>
#include <QKeySequence>
#include <QShortcut>
#include <QSignalBlocker>
#include <QStandardPaths>
#include <QFont>
#include <QHBoxLayout>
#include <QHeaderView>
#include <QLabel>
#include <QLineEdit>
#include <QMetaType>
#include <QPlainTextEdit>
#include <QProcess>
#include "netscannerpanel.h"
#include <QPushButton>
#include <QRegularExpression>
#include <QScrollArea>
#include <QScreen>
#include <QSerialPortInfo>
#include <QStatusBar>
#include <QStyle>
#include <QThread>
#include <QTableWidget>
#include <QTabWidget>
#include <QTime>
#include <QTimer>
#include <QVBoxLayout>

#include <cmath>
#include <cstdio>

namespace {

// Dynamic-property states repaint only after a repolish.
void repolish(QWidget *w)
{
    w->style()->unpolish(w);
    w->style()->polish(w);
}

const qint16 kZoyiVid = 0x0483; // STMicro CDC
const qint16 kZoyiPid = 0x572A;

} // namespace

MainWindow::MainWindow(const QString &autoPort, bool verbose, int mcpPort, QWidget *parent)
    : QMainWindow(parent)
    , m_verbose(verbose)
    , m_cliPort(autoPort)
{
    setWindowTitle(tr("ZOYI ZT703S / ZT706S - zoyi_gui %1").arg(QLatin1String(ZOYI_GUI_VERSION)));
    resize(1440, 900);

    // --- Toolbar --------------------------------------
    auto *topbar = new QWidget(this);
    topbar->setObjectName(QStringLiteral("topbar"));
    topbar->setAttribute(Qt::WA_StyledBackground, true);
    auto *tlay = new QHBoxLayout(topbar);
    tlay->setContentsMargins(10, 7, 10, 7);
    tlay->setSpacing(10);

    m_chip = new QLabel(QStringLiteral("OFFLINE"), topbar);
    m_chip->setObjectName(QStringLiteral("stateChip"));
    m_chip->setAlignment(Qt::AlignCenter);
    setChipState(QStringLiteral("stop"), tr("OFFLINE"));
    tlay->addWidget(m_chip);

    // Scope chrome: Run/Stop, ARM, Center.
    m_run = new QPushButton(tr("Run"), topbar);
    m_run->setProperty("cls", QStringLiteral("primary"));
    m_run->setToolTip(tr("Start or stop capturing waveforms (Space)"));
    connect(m_run, &QPushButton::clicked, this,
            [this] { emit wantRunStop(!m_acqRunning); });
    tlay->addWidget(m_run);
    m_arm = new QPushButton(tr("Arm"), topbar);
    m_arm->setToolTip(tr("Arm one single capture; the meter holds it when triggered (A)"));
    connect(m_arm, &QPushButton::clicked, this, [this] { emit wantArm(); });
    tlay->addWidget(m_arm);
    m_center = new QPushButton(tr("Center"), topbar);
    m_center->setToolTip(tr("Center the trigger point horizontally (C)"));
    tlay->addWidget(m_center);
    // Force trigger, Autoscale.
    m_force = new QPushButton(tr("Force"), topbar);
    m_force->setToolTip(tr("Force one trigger now"));
    connect(m_force, &QPushButton::clicked, this, [this] { emit wantSet(QStringLiteral("TFOR")); });
    m_autoscale = new QPushButton(tr("Autoscale"), topbar);
    m_autoscale->setToolTip(tr("Let the meter pick V/div, timebase and trigger"));
    connect(m_autoscale, &QPushButton::clicked, this,
            [this] { emit wantSet(QStringLiteral("AUT")); });
    for (QPushButton *b : {m_force, m_autoscale})
        tlay->addWidget(b);
    // Three-dots menu: Screenshot, Remote, Save, Device, Auto-reconnect.
    m_more = new QPushButton(QStringLiteral("..."), topbar);
    m_more->setToolTip(tr("More actions (Screenshot, Remote, Save, Device, Reconnect)"));
    {
        auto *menu = new QMenu(m_more);
        m_shotAct = menu->addAction(tr("Screenshot (Ctrl+P)"), this, [this] {
            emit wantRequest(1, QStringLiteral("DISP:DATA?"), true);
        });
        m_remoteAct = menu->addAction(tr("Remote"));
        m_remoteAct->setCheckable(true);
        connect(m_remoteAct, &QAction::triggered, this, [this](bool on) {
            emit wantSet(QStringLiteral("SYST:REM %1").arg(on ? 1 : 0));
            emit wantRequest(2, QStringLiteral("SYST:REM?"), false);
        });
        m_saveMenu = menu->addMenu(tr("Save"));
        m_saveMenu->addAction(tr("Shown frame (CSV)..."), this, [this] { saveCsv(false); });
        m_saveMenu->addAction(tr("Whole record (CSV)..."), this, [this] { saveCsv(true); });
        m_deviceAct = menu->addAction(tr("Device..."), this, &MainWindow::showDeviceInfo);
        auto *plcAct = menu->addAction(tr("PLC / SLAC / ISO 15118 (experimental)..."));
        connect(plcAct, &QAction::triggered, this, &MainWindow::showPlcPanel);
        menu->addAction(tr("NET scanner (1h scope / 24h PC)..."), this, &MainWindow::showNetPanel);
        m_calAct = menu->addAction(tr("Scope calibration guide..."), this, [this] {
            m_cal->show();
            m_cal->raise();
            m_cal->activateWindow();
        });
        m_calAct->setToolTip(tr("Step through the meter's scope calibration and check the result before and after"));
        m_analysisAct = menu->addAction(tr("FFT and Bode"));
        m_analysisAct->setCheckable(true);
        m_analysisAct->setEnabled(false);
        m_analysisAct->setToolTip(tr("Spectrum and Bode sweep from the meter (OpenOSC with SYST:CAP?)"));
        m_menusAct = menu->addAction(tr("Meter menus"));
        m_menusAct->setCheckable(true);
        m_menusAct->setEnabled(false);
        m_menusAct->setToolTip(tr("The meter's own menus (Display, channels, DMM, layouts, colors) row by row"));
        menu->addSeparator();
        m_autoReAct = menu->addAction(tr("Auto-reconnect"));
        m_autoReAct->setCheckable(true);
        m_autoReAct->setChecked(true);
        m_parAct = menu->addAction(tr("Keep the link on mode changes"));
        m_parAct->setCheckable(true);
        m_parAct->setChecked(false);
        m_allPortsAct = menu->addAction(tr("Show all serial ports"));
        m_allPortsAct->setCheckable(true);
        m_allPortsAct->setToolTip(tr("List every serial port, not only ZOYI meters. The app connects at startup "
                                     "only to a ZOYI meter or a port named on the command line."));
        m_parAct->setToolTip(tr("SYST:PAR ON (OpenOSC 0.22.10 or later): Scope, DMM and Generator share one "
                                "session, so a mode change keeps the USB link. Parallel mode belongs to the meter: "
                                "Disconnect and quit turn off one this app turned on (never one found on), but a "
                                "dropped link or a busy meter can leave it on. "
                                "Takes effect on the next connect."));
        menu->addSeparator();
        m_mcpAct = menu->addAction(tr("MCP server"));
        m_mcpAct->setCheckable(true);
        m_mcpAct->setToolTip(tr("Lets AI assistants and scripts on this computer use the meter through this "
                                "app (Model Context Protocol, http://127.0.0.1:PORT/mcp)"));
        m_more->setMenu(menu);
    }
    tlay->addWidget(m_more);
    // 5/6: meter mode. A change restarts the meter's USB link (not in SYST:PAR mode), Reconnect
    // brings it back and SYST:MODE? then picks the page.
    m_mode = new QComboBox(topbar);
    m_mode->addItem(tr("Scope"), QStringLiteral("SCOP"));
    m_mode->addItem(tr("DMM"), QStringLiteral("DMM"));
    m_mode->addItem(tr("Generator"), QStringLiteral("GEN"));
    m_mode->setToolTip(tr("Switch meter mode. The USB connection restarts on a change"));
    connect(m_mode, QOverload<int>::of(&QComboBox::activated), this,
            [this](int i) { switchMode(m_mode->itemData(i).toString()); });
    tlay->insertWidget(1, m_mode);
    for (QPushButton *b : {m_run, m_arm, m_center, m_force, m_autoscale})
        b->setEnabled(false);
    m_shotAct->setEnabled(false);
    m_remoteAct->setEnabled(false);
    m_saveMenu->setEnabled(false);
    m_deviceAct->setEnabled(false);
    m_mode->setEnabled(false);

    // No "Port" label and no spacer (test pass 1, bug 2): the combo takes
    // the spare width and shrinks cleanly without overlapping Refresh/Connect.
    m_ports = new QComboBox(topbar);
    m_ports->setObjectName(QStringLiteral("portCombo"));
    m_ports->setToolTip(tr("Serial port of the meter"));
    m_ports->setMinimumWidth(80);
    m_ports->setSizePolicy(QSizePolicy::Ignored, QSizePolicy::Fixed);
    m_ports->setSizeAdjustPolicy(QComboBox::AdjustToMinimumContentsLengthWithIcon);
    m_ports->setMinimumContentsLength(6);
    tlay->addWidget(m_ports, 1);

    m_refresh = new QPushButton(tr("Refresh"), topbar);
    connect(m_refresh, &QPushButton::clicked, this, &MainWindow::refreshPorts);
    tlay->addWidget(m_refresh);

    m_connect = new QPushButton(tr("Connect"), topbar);
    m_connect->setProperty("cls", QStringLiteral("primary"));
    connect(m_connect, &QPushButton::clicked, this, &MainWindow::toggleConnect);
    tlay->addWidget(m_connect);

    m_reTimer = new QTimer(this);
    m_reTimer->setInterval(1500);
    connect(m_reTimer, &QTimer::timeout, this, &MainWindow::autoConnect);

    m_link = new QLabel(topbar);
    m_link->setObjectName(QStringLiteral("linkChip"));
    m_link->setProperty("cls", QStringLiteral("chip"));
    setLinkChip(QStringLiteral("#64748b"), tr("not connected"));
    // The link chip sits on the right of the status bar (added there below),
    // the toolbar has no room left for it on the Scope page.

    setMenuWidget(topbar);

    // --- Central waveform view ---------------------------------------
    // Plot over the buffer overview strip.
    auto *centerBox = new QWidget(this);
    auto *clay = new QVBoxLayout(centerBox);
    clay->setContentsMargins(0, 0, 0, 0);
    clay->setSpacing(0);
    m_horiz = new HorizBar(centerBox);
    clay->addWidget(m_horiz);
    m_view = new WaveView(centerBox);
    clay->addWidget(m_view, 1);
    clay->addWidget(new OverviewStrip(m_view, centerBox));
    // Bottom row: measurements and hardware counter.
    auto *bottom = new QWidget(centerBox);
    bottom->setObjectName(QStringLiteral("bottomRow"));
    bottom->setAttribute(Qt::WA_StyledBackground, true);
    auto *blay = new QHBoxLayout(bottom);
    blay->setContentsMargins(8, 3, 8, 3);
    blay->setSpacing(8);
    m_meas = new MeasBar(bottom);
    blay->addWidget(m_meas, 1);
    clay->addWidget(bottom);
    m_stack = new QStackedWidget(this);
    m_stack->addWidget(centerBox);
    m_dmm = new DmmPanel(m_stack);
    m_stack->addWidget(m_dmm);
    m_gen = new GenPanel(m_stack);
    m_gen->setActive(false);
    m_stack->addWidget(m_gen);
    setCentralWidget(m_stack);
    connect(m_dmm, &DmmPanel::wantRequest, this, &MainWindow::wantRequest);
    connect(m_dmm, &DmmPanel::wantSet, this, &MainWindow::wantSet);
    connect(m_gen, &GenPanel::wantRequest, this, &MainWindow::wantRequest);
    connect(m_gen, &GenPanel::wantSet, this, &MainWindow::wantSet);
    connect(m_center, &QPushButton::clicked, m_view, &WaveView::centerTrigger);
    connect(m_horiz, &HorizBar::timebaseStep, m_view, &WaveView::zoomStep);

    // --- Left control dock ------------------------
    m_controls = new ControlDock(this);
    auto *left = new QDockWidget(tr("Channels"), this);
    left->setObjectName(QStringLiteral("channelsDock"));
    m_leftDock = left;
    left->setAllowedAreas(Qt::LeftDockWidgetArea | Qt::RightDockWidgetArea);
    left->setFeatures(QDockWidget::DockWidgetMovable);
    left->setTitleBarWidget(new QWidget(left));
    // Scrolls when the cards (two channels + trigger) outgrow the window.
    auto *leftScroll = new QScrollArea(left);
    leftScroll->setFrameShape(QFrame::NoFrame);
    leftScroll->setHorizontalScrollBarPolicy(Qt::ScrollBarAlwaysOff);
    leftScroll->setWidgetResizable(true);
    leftScroll->setWidget(m_controls);
    leftScroll->setFixedWidth(m_controls->width() + 10);
    left->setWidget(leftScroll);
    addDockWidget(Qt::LeftDockWidgetArea, left);

    // --- Right dock: FFT and Bode from the meter -------
    m_analysis = new AnalysisPanel(this);
    m_analysisDock = new QDockWidget(tr("FFT and Bode"), this);
    m_analysisDock->setObjectName(QStringLiteral("analysisDock"));
    m_analysisDock->setAllowedAreas(Qt::LeftDockWidgetArea | Qt::RightDockWidgetArea | Qt::BottomDockWidgetArea);
    m_analysisDock->setWidget(m_analysis);
    addDockWidget(Qt::RightDockWidgetArea, m_analysisDock);
    m_analysisDock->hide();
    buildNetPanel();
    m_plcDock = new QDockWidget(tr("PLC / SLAC / ISO 15118 (experimental)"), this);
    m_plcDock->setObjectName(QStringLiteral("plcPocDock"));
    m_plcDock->setAllowedAreas(Qt::LeftDockWidgetArea | Qt::RightDockWidgetArea
                               | Qt::BottomDockWidgetArea);
    auto *plcBody = new QWidget(m_plcDock);
    auto *plcLayout = new QVBoxLayout(plcBody);
    plcLayout->setContentsMargins(8, 8, 8, 8);
    auto *plcHelp = new QLabel(
        tr("Live monitoring receives HomePlug Beacons and attempts SLAC and ISO 15118 decoding from complete packets. "
           "The waveform connection pauses while the monitor owns USB; Stop restores the scope settings. "
           "Encrypted or incomplete messages are labelled explicitly. Open a saved packet capture to inspect a session without the scope."),
        plcBody);
    plcHelp->setWordWrap(true);
    plcLayout->addWidget(plcHelp);
    auto *plcChannelRow = new QHBoxLayout;
    plcChannelRow->addWidget(new QLabel(tr("Physical input:"), plcBody));
    m_plcChannel = new QComboBox(plcBody);
    m_plcChannel->addItem(QStringLiteral("CH1"), 0);
    m_plcChannel->addItem(QStringLiteral("CH2"), 1);
    m_plcChannel->setCurrentIndex(qBound(0, QSettings().value(QStringLiteral("plc/channel"), 1).toInt(), 1));
    plcChannelRow->addWidget(m_plcChannel);
    plcLayout->addLayout(plcChannelRow);
    connect(m_plcChannel, QOverload<int>::of(&QComboBox::currentIndexChanged), this, [this](int index) {
        QSettings().setValue(QStringLiteral("plc/channel"), index);
    });
    auto *plcLiveButtons = new QHBoxLayout;
    m_plcLiveStart = new QPushButton(tr("Start live PLC / HLC"), plcBody);
    m_plcLiveStop = new QPushButton(tr("Stop and restore"), plcBody);
    m_plcReplay = new QPushButton(tr("Open capture..."), plcBody);
    m_plcDemo = new QPushButton(tr("Demo session"), plcBody);
    m_plcDemo->setToolTip(tr("Decode bundled synthetic SLAC / ISO 15118 examples. This does not receive traffic from the scope."));
    m_plcLiveStop->setEnabled(false);
    plcLiveButtons->addWidget(m_plcLiveStart);
    plcLiveButtons->addWidget(m_plcLiveStop);
    plcLiveButtons->addWidget(m_plcReplay);
    plcLiveButtons->addWidget(m_plcDemo);
    plcLayout->addLayout(plcLiveButtons);
    connect(m_plcLiveStart, &QPushButton::clicked, this, &MainWindow::startPlcLive);
    connect(m_plcLiveStop, &QPushButton::clicked, this, [this] {
        if (m_plcReplayActive) stopPlcReplay(); else stopPlcLive();
    });
    connect(m_plcReplay, &QPushButton::clicked, this, &MainWindow::startPlcReplay);
    connect(m_plcDemo, &QPushButton::clicked, this, [this] {
        startPlcReplayFile(QDir(QCoreApplication::applicationDirPath()).filePath(QStringLiteral("plc_poc/fixtures/hlc_demo.pcap")), true);
    });
    m_plcLiveStatus = new QLabel(tr("Live monitor idle. Connect the scope, then press Start."), plcBody);
    m_plcLiveStatus->setTextFormat(Qt::PlainText);
    m_plcLiveStatus->setWordWrap(true);
    plcLayout->addWidget(m_plcLiveStatus);
    m_plcTabs = new QTabWidget(plcBody);
    auto *capturePage = new QWidget(m_plcTabs);
    auto *captureLayout = new QVBoxLayout(capturePage);
    captureLayout->setContentsMargins(0, 4, 0, 0);
    m_plcLiveTable = new QTableWidget(0, 7, plcBody);
    m_plcLiveTable->setHorizontalHeaderLabels({tr("Received"), tr("Sequence"), tr("Result"), tr("Header CRC24"),
                                              tr("Payload CRC32"), tr("Network ID"), tr("Source TEI")});
    m_plcLiveTable->setEditTriggers(QAbstractItemView::NoEditTriggers);
    m_plcLiveTable->setSelectionBehavior(QAbstractItemView::SelectRows);
    m_plcLiveTable->setSelectionMode(QAbstractItemView::SingleSelection);
    m_plcLiveTable->setSortingEnabled(false);
    m_plcLiveTable->verticalHeader()->hide();
    m_plcLiveTable->horizontalHeader()->setSectionResizeMode(QHeaderView::ResizeToContents);
    m_plcLiveTable->horizontalHeader()->setStretchLastSection(true);
    m_plcLiveTable->setMinimumHeight(150);
    m_plcLiveTable->setToolTip(tr("Latest 100 captures. Times are local PC receipt times, not precise packet transmit times. Select a row for details."));
    captureLayout->addWidget(m_plcLiveTable, 2);
    m_plcLiveDetails = new QPlainTextEdit(plcBody);
    m_plcLiveDetails->setReadOnly(true);
    m_plcLiveDetails->setPlaceholderText(tr("Select a capture to inspect verification, Beacon fields, quality and file paths."));
    m_plcLiveDetails->setMaximumHeight(120);
    captureLayout->addWidget(m_plcLiveDetails);
    connect(m_plcLiveTable, &QTableWidget::itemSelectionChanged, this, [this] {
        const auto *item = m_plcLiveTable->item(m_plcLiveTable->currentRow(), 0);
        m_plcLiveDetails->setPlainText(item ? item->data(Qt::UserRole).toString() : QString());
    });
    auto *protocolPage = new QWidget(m_plcTabs);
    auto *protocolLayout = new QVBoxLayout(protocolPage);
    protocolLayout->setContentsMargins(0, 4, 0, 0);
    m_plcProtocolCount = new QLabel(tr("No protocol messages yet. Missing packets or encryption can prevent decoding."), protocolPage);
    m_plcProtocolCount->setTextFormat(Qt::PlainText);
    m_plcProtocolCount->setWordWrap(true);
    protocolLayout->addWidget(m_plcProtocolCount);
    m_plcProtocolTable = new QTableWidget(0, 6, protocolPage);
    m_plcProtocolTable->setHorizontalHeaderLabels({tr("Time"), tr("Protocol"), tr("Message"), tr("Direction"), tr("Status"), tr("Summary")});
    m_plcProtocolTable->setEditTriggers(QAbstractItemView::NoEditTriggers);
    m_plcProtocolTable->setSelectionBehavior(QAbstractItemView::SelectRows);
    m_plcProtocolTable->setSelectionMode(QAbstractItemView::SingleSelection);
    m_plcProtocolTable->setSortingEnabled(false);
    m_plcProtocolTable->setWordWrap(false);
    m_plcProtocolTable->verticalHeader()->hide();
    m_plcProtocolTable->horizontalHeader()->setSectionResizeMode(QHeaderView::Interactive);
    const int protocolWidths[] = {100, 105, 190, 160, 115, 300};
    for (int c = 0; c < 6; ++c) m_plcProtocolTable->setColumnWidth(c, protocolWidths[c]);
    m_plcProtocolTable->horizontalHeader()->setStretchLastSection(true);
    m_plcProtocolTable->setMinimumHeight(190);
    m_plcProtocolTable->setToolTip(tr("Latest 100 protocol messages. Selecting a row keeps it still while new messages arrive. Capture timestamps and full fields are retained in the details."));
    protocolLayout->addWidget(m_plcProtocolTable, 2);
    m_plcProtocolDetails = new QPlainTextEdit(protocolPage);
    m_plcProtocolDetails->setReadOnly(true);
    m_plcProtocolDetails->setPlaceholderText(tr("Select a message for decoded fields, endpoints, capture source, raw bytes and any limitations."));
    m_plcProtocolDetails->setMinimumHeight(140);
    protocolLayout->addWidget(m_plcProtocolDetails, 1);
    connect(m_plcProtocolTable, &QTableWidget::itemSelectionChanged, this, [this] {
        const auto *item = m_plcProtocolTable->item(m_plcProtocolTable->currentRow(), 0);
        m_plcProtocolDetails->setPlainText(item ? item->data(Qt::UserRole).toString() : QString());
    });
    m_plcTabs->addTab(protocolPage, tr("SLAC / ISO 15118"));
    m_plcTabs->addTab(capturePage, tr("RF captures / Beacons"));
    plcLayout->addWidget(m_plcTabs, 3);
    plcLayout->addWidget(new QLabel(tr("Manual stopped captures (arm the scope yourself):"), plcBody));
    m_plcHighpass = new QCheckBox(tr("Filter CP PWM (1.8 MHz high-pass)"), plcBody);
    m_plcHighpass->setChecked(QSettings().value(QStringLiteral("plc/highpass"), true).toBool());
    m_plcHighpass->setToolTip(tr("Applied during decoding only. Saved samples stay unchanged. Cannot restore clipped PLC signals."));
    plcLayout->addWidget(m_plcHighpass);
    connect(m_plcHighpass, &QCheckBox::toggled, this, [](bool on) {
        QSettings().setValue(QStringLiteral("plc/highpass"), on);
    });
    m_plcBeacon = new QCheckBox(tr("Decode complete Beacon (CRC32)"), plcBody);
    m_plcBeacon->setChecked(QSettings().value(QStringLiteral("plc/beacon"), true).toBool());
    m_plcBeacon->setToolTip(tr("Requires both header CRC24 and payload CRC32. Disable for PHY headers only."));
    plcLayout->addWidget(m_plcBeacon);
    connect(m_plcBeacon, &QCheckBox::toggled, this, [](bool on) {
        QSettings().setValue(QStringLiteral("plc/beacon"), on);
    });
    m_plcNext = new QCheckBox(tr("Decode next stopped raw capture"), plcBody);
    plcLayout->addWidget(m_plcNext);
    m_plcContinuous = new QCheckBox(tr("Save and queue each new stopped capture"), plcBody);
    plcLayout->addWidget(m_plcContinuous);
    m_plcStatus = new QLabel(plcBody);
    m_plcStatus->setWordWrap(true);
    plcLayout->addWidget(m_plcStatus);
    auto *plcFolder = new QPushButton(tr("Open saved captures"), plcBody);
    plcLayout->addWidget(plcFolder);
    connect(plcFolder, &QPushButton::clicked, this, [this] {
        const QString path = m_plcLiveOutput.isEmpty() ? plcCaptureDirectory() : m_plcLiveOutput;
        QDir().mkpath(path);
        QDesktopServices::openUrl(QUrl::fromLocalFile(path));
    });
    m_plcLog = new QPlainTextEdit(plcBody);
    m_plcLog->setReadOnly(true);
    m_plcLog->setMaximumBlockCount(1000);
    m_plcLog->setMaximumHeight(120);
    plcLayout->addWidget(m_plcLog, 1);
    auto *plcScroll = new QScrollArea(m_plcDock);
    plcScroll->setWidgetResizable(true);
    plcScroll->setFrameShape(QFrame::NoFrame);
    plcScroll->setWidget(plcBody);
    m_plcDock->setWidget(plcScroll);
    addDockWidget(Qt::RightDockWidgetArea, m_plcDock);
    m_plcDock->hide();
    m_plcLiveProcess = new QProcess(this);
    // Keep diagnostic stderr separate: stdout is a framed JSONL protocol.
    connect(m_plcLiveProcess, &QProcess::readyReadStandardOutput, this, [this] {
        readPlcLive(m_plcLiveProcess->readAllStandardOutput());
    });
    connect(m_plcLiveProcess, &QProcess::readyReadStandardError, this, [this] {
        const QByteArray text = m_plcLiveProcess->readAllStandardError();
        if (!text.isEmpty()) m_plcLog->appendPlainText(QString::fromUtf8(text.left(16384)));
    });
    connect(m_plcLiveProcess, &QProcess::started, this, [this] {
        if (m_plcLiveStopping) m_plcLiveProcess->write("STOP\n");
    });
    connect(m_plcLiveProcess, &QProcess::errorOccurred, this, [this](QProcess::ProcessError error) {
        if (error != QProcess::FailedToStart) return;
        m_plcLog->appendPlainText(tr("Live backend could not start: %1").arg(m_plcLiveProcess->errorString()));
        // FailedToStart means Python never acquired the serial port.
        finishPlcLive(true);
    });
    connect(m_plcLiveProcess, QOverload<int, QProcess::ExitStatus>::of(&QProcess::finished), this,
            [this](int code, QProcess::ExitStatus exitStatus) {
        readPlcLive(m_plcLiveProcess->readAllStandardOutput());
        if (!m_plcLiveBuffer.isEmpty()) readPlcLive(QByteArray("\n"));
        const bool restored = m_plcLiveSawStopped && m_plcLiveRestored && exitStatus == QProcess::NormalExit;
        m_plcLog->appendPlainText(tr("Live backend exited (%1). Scope restoration: %2. Files: %3")
                                 .arg(code).arg(restored ? tr("confirmed") : tr("NOT confirmed"), m_plcLiveOutput));
        finishPlcLive(restored);
    });
    m_plcLiveStopNotice = new QTimer(this);
    m_plcLiveStopNotice->setSingleShot(true);
    connect(m_plcLiveStopNotice, &QTimer::timeout, this, [this] {
        m_plcLiveStatus->setText(tr("Still stopping. Waiting for USB to close and scope settings to restore; the app will stay open."));
        m_plcLog->appendPlainText(tr("Stop is taking longer than 45 s. The backend has not been killed; waiting for safe restoration."));
    });
    m_plcReplayProcess = new QProcess(this);
    connect(m_plcReplayProcess, &QProcess::readyReadStandardOutput, this, [this] {
        readPlcLive(m_plcReplayProcess->readAllStandardOutput());
    });
    connect(m_plcReplayProcess, &QProcess::readyReadStandardError, this, [this] {
        const auto text = m_plcReplayProcess->readAllStandardError();
        if (!text.isEmpty()) m_plcLog->appendPlainText(QString::fromUtf8(text.left(16384)));
    });
    connect(m_plcReplayProcess, &QProcess::started, this, [this] {
        if (m_plcReplayStopping) m_plcReplayProcess->write("STOP\n");
    });
    connect(m_plcReplayProcess, &QProcess::errorOccurred, this, [this](QProcess::ProcessError error) {
        if (error == QProcess::FailedToStart) {
            m_plcLog->appendPlainText(tr("Capture reader could not start: %1").arg(m_plcReplayProcess->errorString()));
            finishPlcReplay(false);
        }
    });
    connect(m_plcReplayProcess, QOverload<int, QProcess::ExitStatus>::of(&QProcess::finished), this,
            [this](int code, QProcess::ExitStatus exitStatus) {
        readPlcLive(m_plcReplayProcess->readAllStandardOutput());
        if (!m_plcLiveBuffer.isEmpty()) readPlcLive(QByteArray("\n"));
        finishPlcReplay(code == 0 && exitStatus == QProcess::NormalExit && m_plcReplaySawStopped);
    });
    m_plcProcess = new QProcess(this);
    m_plcProcess->setProcessChannelMode(QProcess::MergedChannels);
    connect(m_plcProcess, &QProcess::readyRead, this, [this] {
        const QByteArray bytes = m_plcProcess->readAll();
        if (m_plcBeaconRunning) {
            // Beacon CLI emits JSON. Show a short verified summary when it finishes,
            // keeping bounded raw output only as a fallback if no sidecar was written.
            const qsizetype room = 262144 - m_plcDecoderOutput.size();
            if (room > 0) m_plcDecoderOutput.append(bytes.left(room));
            return;
        }
        const QString out = QString::fromLocal8Bit(bytes);
        if (!out.isEmpty()) {
            m_plcLog->moveCursor(QTextCursor::End);
            m_plcLog->insertPlainText(out);
            m_plcLog->ensureCursorVisible();
        }
    });
    m_plcDeadline = new QTimer(this);
    m_plcDeadline->setSingleShot(true);
    connect(m_plcDeadline, &QTimer::timeout, this, [this] {
        m_plcLog->appendPlainText(tr("Decoder timeout (45 s). Capture kept: %1").arg(m_plcCapturePath));
        m_plcProcess->kill();
    });
    connect(m_plcProcess, &QProcess::errorOccurred, this, [this](QProcess::ProcessError error) {
        if (error != QProcess::FailedToStart) return; // finished handles crashes/timeouts.
        m_plcDeadline->stop();
        ++m_plcDeferred;
        m_plcLog->appendPlainText(tr("Could not start Python: %1. Capture kept: %2")
                                  .arg(m_plcProcess->errorString(), m_plcCapturePath));
        m_plcCapturePath.clear();
        updatePlcStatus();
        QTimer::singleShot(0, this, &MainWindow::startNextPlcDecode);
    });
    connect(m_plcProcess,
            QOverload<int, QProcess::ExitStatus>::of(&QProcess::finished), this,
            [this](int code, QProcess::ExitStatus) {
                m_plcDeadline->stop();
                QFile outcome(m_plcCapturePath + QStringLiteral(".decode.json"));
                QJsonObject result;
                if (outcome.open(QIODevice::ReadOnly)) result = QJsonDocument::fromJson(outcome.readAll()).object();
                if (!result.isEmpty()) m_plcLog->appendPlainText(plcOutcomeText(result));
                else if (m_plcBeaconRunning && !m_plcDecoderOutput.isEmpty())
                    m_plcLog->appendPlainText(QString::fromLocal8Bit(m_plcDecoderOutput));
                m_plcLog->appendPlainText(tr("Decoder exited (%1). Capture: %2")
                                              .arg(code).arg(m_plcCapturePath));
                m_plcCapturePath.clear();
                updatePlcStatus();
                QTimer::singleShot(0, this, &MainWindow::startNextPlcDecode);
            });
    updatePlcStatus();
    connect(m_analysis, &AnalysisPanel::wantRequest, this, &MainWindow::wantLatestRequest);
    connect(m_analysis, &AnalysisPanel::wantSet, this, &MainWindow::wantSet);
    connect(m_analysisAct, &QAction::toggled, m_analysisDock, &QDockWidget::setVisible);
    m_menus = new MenuPanel(this);
    m_menusDock = new QDockWidget(tr("Meter menus"), this);
    m_menusDock->setObjectName(QStringLiteral("menusDock"));
    m_menusDock->setAllowedAreas(Qt::LeftDockWidgetArea | Qt::RightDockWidgetArea);
    m_menusDock->setWidget(m_menus);
    addDockWidget(Qt::RightDockWidgetArea, m_menusDock);
    m_menusDock->hide();
    connect(m_menus, &MenuPanel::wantRequest, this, &MainWindow::wantLatestRequest);
    connect(m_menus, &MenuPanel::wantSet, this, &MainWindow::wantSet);
    connect(m_menusAct, &QAction::toggled, m_menusDock, &QDockWidget::setVisible);
    connect(m_menusDock, &QDockWidget::visibilityChanged, this, [this](bool shown) {
        m_menusShown = shown;
        const QSignalBlocker b(m_menusAct);
        m_menusAct->setChecked(m_menusDock->isVisible());
        updateMenus();
    });
    connect(m_analysisDock, &QDockWidget::visibilityChanged, this, [this](bool shown) {
        m_analysisShown = shown;
        const QSignalBlocker b(m_analysisAct);
        m_analysisAct->setChecked(m_analysisDock->isVisible());
        updateAnalysis();
    });

    // --- Status bar -----------------------------------
    auto *sb = new QStatusBar(this);
    sb->setObjectName(QStringLiteral("status"));
    sb->setSizeGripEnabled(false);
    m_statLed = new QLabel(sb);
    m_statTrig = new QLabel(sb);
    m_statAcq = new QLabel(sb);
    m_statCore = new QLabel(sb);
    m_statTrig->setToolTip(tr("Current trigger state"));
    m_statAcq->setToolTip(tr("Sample rate and memory depth"));
    m_statCore->setToolTip(tr("Meter processor clock (USB capture requires the high-speed clock profile)"));
    for (QLabel *l : {m_statLed, m_statTrig, m_statAcq, m_statCore})
        sb->addWidget(l);
    auto *appVersion = new QLabel(QStringLiteral("zoyi_gui %1").arg(QLatin1String(ZOYI_GUI_VERSION)), sb);
    appVersion->setToolTip(tr("Version of this app"));
    appVersion->setStyleSheet(QStringLiteral("color:#64748b"));
    sb->addPermanentWidget(appVersion);
    sb->addPermanentWidget(m_link);
    setStatusBar(sb);
    m_statLed->setText(QStringLiteral("<span style=\"color:#64748b\">&#9679;</span>"));
    m_statTrig->setText(tr("offline"));

    // --- SCPI console dock") ----------------
    auto *dock = new QDockWidget(tr("SCPI traffic (debug)"), this);
    dock->setObjectName(QStringLiteral("consoleDock"));
    dock->setAllowedAreas(Qt::BottomDockWidgetArea | Qt::TopDockWidgetArea);
    auto *body = new QWidget(dock);
    auto *lay = new QVBoxLayout(body);
    lay->setContentsMargins(6, 6, 6, 6);

    m_console = new QPlainTextEdit(body);
    m_console->setObjectName(QStringLiteral("console"));
    m_console->setReadOnly(true);
    m_console->setMaximumBlockCount(4000);
    m_console->setFont(theme::monoFont());
    lay->addWidget(m_console);

    auto *row = new QHBoxLayout;
    m_input = new QLineEdit(body);
    m_input->setObjectName(QStringLiteral("cmdInput"));
    m_input->setPlaceholderText(tr("SCPI command (Enter to send), e.g. *IDN?"));
    connect(m_input, &QLineEdit::returnPressed, this, &MainWindow::sendManual);
    row->addWidget(m_input, 1);
    auto *send = new QPushButton(tr("Send"), body);
    connect(send, &QPushButton::clicked, this, &MainWindow::sendManual);
    row->addWidget(send);
    lay->addLayout(row);

    dock->setWidget(body);
    addDockWidget(Qt::BottomDockWidgetArea, dock);

    // --- Worker thread + client + frame pump ------------------------------
    qRegisterMetaType<WaveFrame>("WaveFrame");
    qRegisterMetaType<DeviceState>("DeviceState");
    qRegisterMetaType<DeviceCaps>("DeviceCaps");
    qRegisterMetaType<meas::Result>("meas::Result");
    m_thread = new QThread(this);
    m_client = new ScpiClient; // no parent: lives in m_thread
    m_pump = new FramePump;    // ditto; drives the client directly in-thread
    m_pump->setClient(m_client);
    m_client->moveToThread(m_thread);
    m_pump->moveToThread(m_thread);
    connect(m_thread, &QThread::finished, m_client, &QObject::deleteLater);
    connect(m_thread, &QThread::finished, m_pump, &QObject::deleteLater);

    connect(this, &MainWindow::wantOpen, m_client, &ScpiClient::openPort);
    connect(this, &MainWindow::wantClose, m_client, &ScpiClient::closePort);
    connect(this, &MainWindow::wantLeave, m_client, &ScpiClient::leaveThenClose);
    connect(this, &MainWindow::wantModeSwitch, m_client, &ScpiClient::commandThenClose);
    connect(this, &MainWindow::wantCommand, m_client, &ScpiClient::command);
    connect(this, &MainWindow::wantQuery, m_client, &ScpiClient::query);

    connect(m_client, &ScpiClient::opened, this, &MainWindow::onOpened);
    connect(m_client, &ScpiClient::closed, this, &MainWindow::onClosed);
    connect(m_client, &ScpiClient::failed, this, &MainWindow::onFailed);
    connect(m_client, &ScpiClient::traffic, this, &MainWindow::onTraffic);
    connect(m_client, &ScpiClient::response, this, &MainWindow::onResponse);
    connect(m_client, &ScpiClient::scpiError, this, &MainWindow::onScpiError);

    // Same-thread (direct) wiring inside the worker: the pump listens to
    // client responses and follows the link state.
    connect(m_client, &ScpiClient::response, m_pump, &FramePump::onText);
    connect(m_client, &ScpiClient::rawResponse, m_pump, &FramePump::onRaw);
    connect(m_client, &ScpiClient::resynced, m_pump, &FramePump::onResynced);
    // 5: the pump starts once SYST:MODE? says SCOP (setMeterMode).
    connect(this, &MainWindow::wantPumpStart, m_pump, &FramePump::start);
    connect(this, &MainWindow::wantPumpStop, m_pump, &FramePump::stop);
    connect(m_client, &ScpiClient::closed, m_pump, &FramePump::stop);
    connect(m_client, &ScpiClient::failed, m_pump, &FramePump::stop);

    // Frames and console notes cross back to the UI thread (queued).
    connect(m_pump, &FramePump::frame, m_view, &WaveView::setFrame);
    connect(m_pump, &FramePump::record, m_view, &WaveView::setRecord);
    connect(m_pump, &FramePump::record, this, &MainWindow::handlePlcRecord);
    connect(m_pump, &FramePump::frame, m_meas, &MeasBar::setFrame);
    connect(m_pump, &FramePump::measReady, m_meas, &MeasBar::setFirmwareMeas);
    connect(m_pump, &FramePump::status, this, &MainWindow::onAcqStatus);
    connect(this, &MainWindow::wantRunStop, m_pump, &FramePump::runStop);
    connect(this, &MainWindow::wantArm, m_pump, &FramePump::arm);
    connect(m_view, &WaveView::centerRequested, m_pump, &FramePump::center);
    connect(m_pump, &FramePump::info, this, &MainWindow::onTraffic);
    // One-off requests and sets from the UI (screenshot, remote, ...).
    connect(this, &MainWindow::wantRequest, m_pump, &FramePump::request);
    connect(this, &MainWindow::wantLatestRequest, m_pump, &FramePump::requestLatest);
    connect(this, &MainWindow::wantSet, m_pump, &FramePump::sendCommand);
    connect(m_pump, &FramePump::reply, this, &MainWindow::onPumpReply);
    m_cal = new CalWizard(this);
    connect(m_pump, &FramePump::frame, m_cal, &CalWizard::onFrame);
    connect(m_pump, &FramePump::stateChanged, m_cal, &CalWizard::onState);
    connect(m_cal, &CalWizard::wantChannel, m_pump, &FramePump::setChannelValue);
    connect(m_cal, &CalWizard::wantTimeScale, m_pump, &FramePump::stepTimeScale);
    connect(m_cal, &CalWizard::wantTrigger, m_pump, &FramePump::setTriggerValue);
    connect(m_cal, &CalWizard::wantRunStop, m_pump, &FramePump::runStop);
    connect(m_cal, &CalWizard::wantSet, m_pump, &FramePump::sendCommand);
    connect(m_cal, &CalWizard::wantRequest, this, &MainWindow::wantRequest);
    connect(m_cal, &CalWizard::wantPumpPause, this, [this](bool pause) {
        if (pause)
            emit wantPumpStop();
        else if (m_online && m_meterMode == QLatin1String("SCOP"))
            emit wantPumpStart();
    });
    connect(m_pump, &FramePump::capsKnown, this, &MainWindow::onCaps);
    auto *shotKey = new QShortcut(QKeySequence(QStringLiteral("Ctrl+P")), this);
    connect(shotKey, &QShortcut::activated, this, [this] {
        if (m_shotAct->isEnabled())
            m_shotAct->trigger();
    });
    // Shortcuts. Line edits and spin boxes keep their own keys (they
    // accept the ShortcutOverride for text keys).
    auto key = [this](const char *seq, QPushButton *b) {
        auto *sc = new QShortcut(QKeySequence(QString::fromLatin1(seq)), this);
        connect(sc, &QShortcut::activated, this, [this, b] {
            if (b->isEnabled() && m_stack->currentIndex() == 0)
                b->click();
        });
    };
    key("Space", m_run);
    key("A", m_arm);
    key("C", m_center);
    // Clean view (OBS capture): plot only, no toolbar, docks,
    // status bar or rows. F11 or the plot's context menu toggles it.
    auto cleanToggle = [this, bottom, dock] {
        const bool clean = menuWidget()->isVisible();
        if (clean && m_stack->currentIndex() == 0)
            m_normalState = saveState();
        m_clean = clean;
        menuWidget()->setVisible(!clean);
        statusBar()->setVisible(!clean);
        bottom->setVisible(!clean);
        m_horiz->setVisible(!clean);
        if (clean)
            dock->hide();
        if (m_leftDock)
            m_leftDock->setVisible(!clean && (m_meterMode.isEmpty() || m_meterMode == QLatin1String("SCOP")));
    };
    // A mode changed on the meter (or by another client) does not always restart its USB link.
    m_modePoll = new QTimer(this);
    m_modePoll->setInterval(2000);
    connect(m_modePoll, &QTimer::timeout, this, [this] {
        if (!m_online || m_leaving)
            return;
        emit wantLatestRequest(5, QStringLiteral("SYST:MODE?"), false, QStringLiteral("mode"));
        const bool recheck = m_parallel && ++m_parTick % 5 == 0; // turned off by another client
        if ((!m_parKnown && m_parAsks < 5) || recheck) { // or a reply lost in the connect burst
            ++m_parAsks;
            emit wantLatestRequest(6, QStringLiteral("SYST:PAR?"), false, QStringLiteral("par"));
        }
    });
    m_capTimer = new QTimer(this);
    m_capTimer->setInterval(3000);
    connect(m_capTimer, &QTimer::timeout, this, [this] {
        if (!m_online || ++m_capTries > 5) {
            m_capTimer->stop();
            return;
        }
        emit wantLatestRequest(4, QStringLiteral("SYST:CAP?"), false, QStringLiteral("cap"));
    });
    m_modeTimer = new QTimer(this);
    m_modeTimer->setSingleShot(true);
    connect(m_modeTimer, &QTimer::timeout, this, [this] {
        if (m_online && m_meterMode.isEmpty())
            setMeterMode(QStringLiteral("SCOP"));
    });
    auto *cleanKey = new QShortcut(QKeySequence(Qt::Key_F11), this);
    connect(cleanKey, &QShortcut::activated, this, cleanToggle);
    connect(m_view, &WaveView::cleanViewToggled, this, cleanToggle);
    auto *saveKey = new QShortcut(QKeySequence::Save, this);
    connect(saveKey, &QShortcut::activated, this, [this] {
        if (m_saveMenu->isEnabled() && m_stack->currentIndex() == 0)
            saveCsv(false);
    });

    // Device state model: the dock shows read-back values, its sets and
    // the ground tag drags go through the pump (set + read-back barrier).
    connect(m_pump, &FramePump::stateChanged, m_controls, &ControlDock::setState);
    connect(m_controls, &ControlDock::channelValue, m_pump, &FramePump::setChannelValue);
    connect(m_controls, &ControlDock::optimizeRequested, this, &MainWindow::requestVoltageOptimization);
    connect(this, &MainWindow::wantVoltageOptimization, m_pump, &FramePump::optimizeChannelVoltage);
    connect(m_controls, &ControlDock::resetZoomRequested, this, [this](int channel) {
        m_view->resetVerticalView(channel - 1);
    });
    connect(m_view, &WaveView::verticalViewChanged, this, &MainWindow::updateVoltageView);
    for (int c = 0; c < 2; ++c) {
        auto &pending = m_voltageOptimization[c];
        pending.deadline = new QTimer(this);
        pending.deadline->setSingleShot(true);
        connect(pending.deadline, &QTimer::timeout, this, [this, c] {
            auto &p = m_voltageOptimization[c];
            if (!p.pending) return;
            p.pending = false;
            m_controls->setOptimizePending(c + 1, false);
            statusBar()->showMessage(p.confirmed
                ? tr("Optimize: range applied, but no new matching capture yet. Display zoom kept; use Arm or 1:1.")
                : tr("Optimize did not finish. Display zoom kept; check the connection."), 10000);
        });
    }
    connect(m_pump, &FramePump::voltageOptimized, this,
            [this](int channel, bool success, double scale, double offset, const QString &message, int baselineSequence) {
        if (channel < 1 || channel > 2) return;
        auto &pending = m_voltageOptimization[channel - 1];
        if (!pending.pending) return;
        onTraffic(QStringLiteral(". Optimize %1: %2").arg(theme::channelName(channel - 1), message));
        if (!success) {
            pending.pending = false;
            pending.deadline->stop();
            m_controls->setOptimizePending(channel, false);
            statusBar()->showMessage(tr("Optimize: %1. Display zoom kept.").arg(message), 9000);
            return;
        }
        if (pending.confirmed) return;
        pending.confirmed = true;
        pending.previousSequence = qMax(pending.previousSequence, baselineSequence);
        pending.scale = scale;
        pending.offset = offset;
        pending.deadline->start(10000);
        if (pending.single) emit wantArm(); // Improve a held trace with one new acquisition.
        statusBar()->showMessage(tr("Optimize: %1. Waiting for a new capture...").arg(message), 10000);
    });
    connect(m_pump, &FramePump::frame, this, &MainWindow::checkVoltageOptimizationFrame);
    connect(m_pump, &FramePump::record, this, &MainWindow::checkVoltageOptimizationFrame);
    // Trigger: dock + level tag drag -> pump; model -> view + status bar.
    connect(m_controls, &ControlDock::triggerValue, m_pump, &FramePump::setTriggerValue);
    connect(m_controls, &ControlDock::trigAlignChanged, m_pump, &FramePump::setTrigAlign);
    connect(m_controls, &ControlDock::triggerMidpoint, this, [this](int source) {
        // The meter has no SCPI for it: the middle of the shown frame's band.
        const ChannelFrame &cf = m_view->frame().ch[source - 1];
        if (!m_view->hasFrame() || !cf.valid || cf.v.isEmpty()) {
            statusBar()->showMessage(tr("50%: no %1 data yet").arg(theme::channelName(source - 1)), 4000);
            return;
        }
        float lo = cf.v.first(), hi = lo;
        for (float x : cf.v) {
            lo = qMin(lo, x);
            hi = qMax(hi, x);
        }
        for (float x : cf.vHi)
            hi = qMax(hi, x);
        m_pump->setTriggerValue(DeviceState::TLev, (double(lo) + hi) / 2.0);
    });
    connect(m_view, &WaveView::renderSincChanged, m_pump, &FramePump::setTrigAlignSinc);
    connect(m_controls, &ControlDock::cursorModeChanged, m_view, &WaveView::setCursorMode);
    connect(m_controls, &ControlDock::cursorChannelChanged, m_view, &WaveView::setCursorChannel);
    connect(m_view, &WaveView::cursorsChanged, m_controls, &ControlDock::setCursorReadout);
    connect(m_view, &WaveView::triggerLevelRequested, m_pump, [this](double v) {
        m_pump->setTriggerValue(DeviceState::TLev, v);
    });
    connect(m_pump, &FramePump::stateChanged, this, [this](const DeviceState &s) {
        applySwap((s.tele.known & (1 << DeviceState::YSwap)) && s.tele.swap);
        m_view->setTrigger(s.trig.source, s.trig.level,
                           s.trig.known & (1 << DeviceState::TLev));
        setStatusTele(s.tele.srat, s.tele.mdep, s.tele.coreHz, s.tele.known);
        m_horiz->setRoll(s.tele.known & (1 << DeviceState::YRoll), s.tele.roll);
        m_meas->setCounter(s.tele.known & (1 << DeviceState::YFcnt), s.tele.fcnt,
                           (s.tele.known & (1 << DeviceState::YFqual)) ? s.tele.fqual : -1,
                           s.trig.source);
    });
    connect(m_horiz, &HorizBar::rollChanged, m_pump, &FramePump::setRoll);
    connect(m_view, &WaveView::channelOffsetRequested, m_pump,
            [this](int ch, double v) {
                m_pump->setChannelValue(ch, DeviceState::Offs, v);
            });
    connect(m_pump, &FramePump::frame, m_horiz,
            [this](const WaveFrame &f) { m_horiz->setHoriz(f.scal, f.pos); });

    // View-is-the-device: the wheel becomes TIM:SCAL, a drag a pan in
    // the record (running), or STAR/STOP re-fetches (stopped); coalesced
    // UI-lane groups in the pump. Render stats go to the console (debug
    // window).
    connect(m_view, &WaveView::scaleChangeRequested, m_pump,
            &FramePump::stepTimeScale);
    connect(m_view, &WaveView::viewShiftRequested, m_pump, &FramePump::setViewShift);
    connect(m_view, &WaveView::viewWindowChanged, m_pump,
            &FramePump::setViewWindow);
    connect(m_view, &WaveView::renderStats, this,
            [this](double fps, qreal ms, qreal drawMs) {
                onTraffic(QStringLiteral(". render %1 f/s, paint %2 ms, traces %3 ms")
                              .arg(fps, 0, 'f', 1)
                              .arg(ms, 0, 'f', 1)
                              .arg(drawMs, 0, 'f', 1));
            });
    m_thread->start();

    // Window layout, Reconnect and the last port (render options are
    // kept by WaveView itself, trace/*).
    {
        QSettings s;
        const QByteArray geometry = s.value(QStringLiteral("window/geometry")).toByteArray();
        if (geometry.isEmpty() || !restoreGeometry(geometry))
            setWindowState(windowState() | Qt::WindowMaximized); // first start: fill the screen
        restoreState(s.value(QStringLiteral("window/state")).toByteArray());
        dock->hide();
        auto syncLeftWidth = [this](bool collapsed) {
            const int w = collapsed ? 148 : 272;
            m_leftDock->setFixedWidth(w);
            resizeDocks({m_leftDock}, {w}, Qt::Horizontal);
        };
        const bool collapsed = s.value(QStringLiteral("ui/controlsCollapsed"), false).toBool();
        m_controls->setCollapsed(collapsed);
        syncLeftWidth(collapsed);
        connect(m_controls, &ControlDock::collapsedChanged, this, [syncLeftWidth](bool c) {
            QSettings().setValue(QStringLiteral("ui/controlsCollapsed"), c);
            syncLeftWidth(c);
        });
        m_autoReAct->setChecked(s.value(QStringLiteral("link/reconnect"), true).toBool());
        m_parAct->setChecked(s.value(QStringLiteral("link/parallel"), false).toBool());
        m_allPortsAct->setChecked(s.value(QStringLiteral("link/allPorts"), false).toBool());
        connect(m_autoReAct, &QAction::toggled, this, [this](bool on) {
            if (on && !m_online && !m_userClose)
                m_reTimer->start();
        });
        connect(m_allPortsAct, &QAction::toggled, this, [this](bool on) {
            QSettings().setValue(QStringLiteral("link/allPorts"), on);
            refreshPorts();
        });
        const quint16 port = quint16(mcpPort > 0 ? mcpPort : s.value(QStringLiteral("mcp/port"), 8765).toInt());
        connect(m_mcpAct, &QAction::toggled, this, [this, port](bool on) {
            setMcp(on, port);
            QSettings().setValue(QStringLiteral("mcp/enabled"), m_mcpAct->isChecked()); // false if it failed
        });
        m_mcpAct->setText(tr("MCP server (port %1)").arg(port));
        if (mcpPort > 0 || s.value(QStringLiteral("mcp/enabled"), false).toBool()) {
            QSignalBlocker block(m_mcpAct);
            m_mcpAct->setChecked(true);
            setMcp(true, port);
        }
    }
    refreshPorts();
    {
        const QString last = QSettings().value(QStringLiteral("link/port")).toString();
        const int idx = last.isEmpty() ? -1 : m_ports->findData(last);
        if (idx >= 0)
            m_ports->setCurrentIndex(idx);
    }
    if (!autoPort.isEmpty()) {
        const int idx = m_ports->findData(autoPort);
        if (idx >= 0)
            m_ports->setCurrentIndex(idx);
    }
    // The port the command line named, else the only ZOYI meter (autoConnect), never another device.
    if (!autoPort.isEmpty() && m_ports->currentData().toString() == autoPort)
        QTimer::singleShot(250, this, &MainWindow::toggleConnect);
    else if (m_autoReAct->isChecked())
        QTimer::singleShot(250, this, [this] { autoConnect(); m_reTimer->start(); });
}

void MainWindow::closeEvent(QCloseEvent *event)
{
    if (m_netActive) { m_netCloseAfter = true; stopNet(); event->ignore(); return; }
    if (m_plcReplayActive) {
        m_plcReplayCloseAfter = true;
        stopPlcReplay();
        event->ignore();
        return;
    }
    if (m_plcLiveActive) {
        m_plcLiveCloseAfter = true;
        stopPlcLive();
        event->ignore();
        return;
    }
    if (m_cal && m_cal->isVisible())
        m_cal->close(); // sends the scope settings back
    if (!m_forceQuit && !m_calWaited && m_cal && m_cal->restoring() && m_online) {
        m_calWaited = true; // one wait of up to 3 s for them
        QTimer::singleShot(3000, this, [this] { close(); });
        event->ignore();
        return;
    }
    // SYST:PAR OFF must reach the meter before the worker goes: onClosed (or 4 s) closes again.
    if (!m_forceQuit && (m_leaving || leaveParallel())) {
        if (!m_quitting)
            QTimer::singleShot(4000, this, [this] { m_forceQuit = true; close(); });
        m_quitting = m_userClose = true;
        m_reTimer->stop();
        event->ignore();
        return;
    }
    QSettings s;
    s.setValue(QStringLiteral("window/geometry"), saveGeometry());
    // Do not persist docks hidden by Clean view or DMM/GEN pages.
    if (!m_clean && m_stack->currentIndex() == 0)
        s.setValue(QStringLiteral("window/state"), saveState());
    else if (!m_normalState.isEmpty())
        s.setValue(QStringLiteral("window/state"), m_normalState);
    s.setValue(QStringLiteral("link/reconnect"), m_autoReAct->isChecked());
    s.setValue(QStringLiteral("link/parallel"), m_parAct->isChecked());
    if (!m_lastPort.isEmpty())
        s.setValue(QStringLiteral("link/port"), m_lastPort);
    m_userClose = true;
    m_reTimer->stop();
    m_modeTimer->stop();
    QMainWindow::closeEvent(event);
}

bool MainWindow::leaveParallel()
{
    // Only a parallel mode this app turned on (or may have: an unanswered ON); one found on
    // is another client's (a USBTMC script) and stays. OFF is always accepted when it is off.
    if (!m_online || !(m_parOurs || (m_parTried && !m_parKnown)))
        return false;
    emit wantPumpStop();
    emit wantLeave(QStringLiteral("SYST:PAR OFF")); // closes the port
    m_leaving = true;
    if (m_parTried && !m_parKnown)
        m_parOurs = true; // an unanswered ON: ours until a link reads 0
    m_parallel = m_parTried = false; // m_parOurs stays until a link reads 0: the OFF can be lost
    m_dmm->setPrefixed(false);
    m_mode->setEnabled(false);
    m_connect->setEnabled(false);
    m_connect->setText(tr("Disconnecting"));
    return true;
}

void MainWindow::switchMode(const QString &want)
{
    const int i = m_mode->findData(want);
    if (!m_online || i < 0 || want == m_meterMode)
        return;
    if (m_parallel) { // one session for all modes: only the screen changes
        statusBar()->showMessage(tr("Switching the meter to %1").arg(m_mode->itemText(i)), 4000);
        m_modeWant = want;
        m_modeWantClock.start();
        emit wantSet(QStringLiteral("SYST:MODE %1").arg(want));
        emit wantLatestRequest(5, QStringLiteral("SYST:MODE?"), false, QStringLiteral("mode"));
        return;
    }
    statusBar()->showMessage(tr("Switching the meter to %1, the USB link restarts")
                                 .arg(m_mode->itemText(i)),
                             6000);
    // The meter restarts its USB link for the new mode; Reconnect finds the new one and
    // SYST:MODE? picks the page.
    m_modeSwitching = true; // until this link closes
    emit wantModeSwitch(QStringLiteral("SYST:MODE %1").arg(want));
}

MainWindow::Status MainWindow::mcpStatus() const
{
    Status st;
    st.online = m_online;
    st.port = m_port;
    st.idn = m_idn;
    st.mode = m_meterMode;
    st.parallel = m_parallel;
    st.reconnect = m_autoReAct->isChecked();
    return st;
}

bool MainWindow::mcpSwitchMode(const QString &mode, QString *why)
{
    if (!m_online || !m_mode->isEnabled()) {
        *why = tr("The app cannot switch modes now (not connected, or a switch is under way).");
        return false;
    }
    switchMode(mode);
    return true;
}

bool MainWindow::mcpMeasurements(int ch, meas::Result &out, QString *why) const
{
    if (m_meterMode != QLatin1String("SCOP")) {
        *why = tr("The meter is not in scope mode.");
        return false;
    }
    return m_meas->shown(ch, out, why);
}

void MainWindow::setMcp(bool on, quint16 port)
{
    if (!on) {
        if (m_mcp && m_mcp->running())
            onTraffic(QStringLiteral(". MCP server stopped"));
        if (m_mcp)
            m_mcp->stop();
        return;
    }
    if (!m_mcp) {
        m_mcp = new McpServer(this, m_client, this);
        connect(m_client, &ScpiClient::response, m_mcp, &McpServer::onResponse);
        connect(m_client, &ScpiClient::rawResponse, m_mcp, &McpServer::onRawResponse);
        connect(m_client, &ScpiClient::closed, m_mcp, &McpServer::onLinkDown);
        connect(m_client, &ScpiClient::failed, m_mcp, &McpServer::onLinkDown);
        connect(m_mcp, &McpServer::log, this, &MainWindow::onTraffic);
    }
    QString why;
    if (m_mcp->start(port, &why)) {
        onTraffic(QStringLiteral(". MCP server on %1").arg(m_mcp->url()));
        return;
    }
    onTraffic(QStringLiteral("! MCP server: port %1: %2").arg(port).arg(why));
    QSignalBlocker block(m_mcpAct);
    m_mcpAct->setChecked(false);
}

void MainWindow::updateModeTip()
{
    m_mode->setToolTip(m_parallel ? tr("Switch meter mode (parallel mode: the USB link stays)")
                                  : tr("Switch meter mode. The USB connection restarts on a change"));
}

MainWindow::~MainWindow()
{
    if (m_plcProcess && m_plcProcess->state() != QProcess::NotRunning) {
        m_plcProcess->disconnect(this);
        m_plcProcess->kill();
        m_plcProcess->waitForFinished(1000);
    }
    m_thread->quit();
    m_thread->wait(2000);
}

void MainWindow::autoConnect()
{
    if (m_plcLiveActive || (m_netActive && m_netSerial) || m_online || m_userClose || !m_autoReAct->isChecked()) {
        m_reTimer->stop();
        return;
    }
    // The last port once it is back, else the one ZOYI meter: with several, the user picks.
    QStringList zoyi;
    for (const auto &p : QSerialPortInfo::availablePorts()) {
        if (!m_lastPort.isEmpty() && p.portName() == m_lastPort) {
            emit wantOpen(m_lastPort);
            return;
        }
        if (p.vendorIdentifier() == kZoyiVid && p.productIdentifier() == kZoyiPid)
            zoyi << p.portName();
    }
    if (!zoyi.contains(m_autoTried))
        m_autoTried.clear(); // gone: try it again when it is back
    if (zoyi.size() != 1 || zoyi.first() == m_autoTried)
        return; // several meters, none, or this one failed to open already
    m_autoTried = zoyi.first();
    refreshPorts();
    const int idx = m_ports->findData(zoyi.first());
    if (idx >= 0)
        m_ports->setCurrentIndex(idx);
    emit wantOpen(zoyi.first());
}

void MainWindow::refreshPorts()
{
    const QString keep = m_ports->currentData().toString();
    m_ports->clear();
    // ZOYI meters first; other ports only with Show all serial ports (or named on the command line).
    const auto ports = QSerialPortInfo::availablePorts();
    const auto zoyi = [](const QSerialPortInfo &p) {
        return p.vendorIdentifier() == kZoyiVid && p.productIdentifier() == kZoyiPid;
    };
    for (const auto &p : ports)
        if (zoyi(p)) {
            m_ports->addItem(QStringLiteral("%1 - ZOYI %2").arg(p.portName(), p.description()), p.portName());
            m_ports->setItemData(m_ports->count() - 1, true, Qt::UserRole + 1);
        }
    for (const auto &p : ports)
        if (!zoyi(p) && (m_allPortsAct->isChecked() || p.portName() == m_cliPort))
            m_ports->addItem(QStringLiteral("%1 - %2").arg(p.portName(), p.description()), p.portName());
    if (m_ports->count() == 0)
        m_ports->addItem(m_allPortsAct->isChecked() ? tr("No serial ports") : tr("No ZOYI meter found"), QString());
    const int idx = keep.isEmpty() ? -1 : m_ports->findData(keep);
    if (idx >= 0)
        m_ports->setCurrentIndex(idx);
}

void MainWindow::toggleConnect()
{
    if (m_plcLiveActive || (m_netActive && m_netSerial)) return;
    if (m_online) {
        m_userClose = true;
        m_reTimer->stop();
        if (!leaveParallel())
            emit wantClose();
        return;
    }
    const QString port = m_ports->currentData().toString();
    if (port.isEmpty())
        return;
    m_userClose = false;
    m_reTimer->stop();
    emit wantOpen(port);
}

void MainWindow::onOpened(const QString &port)
{
    if (m_plcLiveActive || (m_netActive && m_netSerial)) {
        // A delayed open must never race the live backend for ownership.
        emit wantPumpStop();
        emit wantClose();
        return;
    }
    m_plcLastSequence[0] = m_plcLastSequence[1] = -1;
    m_online = true;
    if (port != m_lastPort)
        m_parOurs = false; // another meter: a parallel mode found there is not ours
    m_port = port;
    m_connect->setText(tr("Disconnect"));
    m_connect->setProperty("cls", QStringLiteral("stop"));
    repolish(m_connect);
    m_ports->setEnabled(false);
    m_refresh->setEnabled(false);
    setChipState(QStringLiteral("ok"), tr("ONLINE"));
    setLinkChip(QStringLiteral("#4ade80"), port);
    m_shotAct->setEnabled(true);
    m_remoteAct->setEnabled(true);
    m_deviceAct->setEnabled(true);
    m_mode->setEnabled(true);
    m_lastPort = port;
    m_autoTried.clear();
    m_userClose = false;
    m_reTimer->stop();
    QSettings().setValue(QStringLiteral("link/port"), port);
    emit wantQuery(QStringLiteral("*IDN?"), ++m_cookie);
    emit wantRequest(2, QStringLiteral("SYST:REM?"), false);
    // 5: the mode picks the page and whether the scope pump runs. Firmware
    // with no SYST:MODE? (or a lost reply): scope after 2.5 s.
    m_meterMode.clear();
    emit wantRequest(3, QStringLiteral("SYST:MODE?"), false);
    m_parallel = m_parTried = m_parKnown = false; // m_parOurs survives a lost link
    m_parAsks = 1;
    m_parZeros = m_parTick = 0;
    m_dmm->setPrefixed(false);
    updateModeTip();
    emit wantRequest(6, QStringLiteral("SYST:PAR?"), false); // even with the option off: it may be on
    m_modeTimer->start(2500);
    // 4: what the firmware serves, in any mode (the pump probes it only in scope mode);
    // asked again every 3 s until it answers (a reply lost in the connect burst).
    m_capTries = 0;
    emit wantLatestRequest(4, QStringLiteral("SYST:CAP?"), false, QStringLiteral("cap"));
    m_capTimer->start();
    m_modePoll->start();
}

void MainWindow::onClosed()
{
    cancelVoltageOptimizations();
    m_online = false;
    m_idn.clear();
    m_capsModel.clear();
    if (m_cal) {
        m_cal->setLink(false, QString());
        m_cal->setCalCaps({});
    }
    m_port.clear();
    m_modeTimer->stop();
    m_connect->setText(tr("Connect"));
    m_connect->setEnabled(true);
    m_connect->setProperty("cls", QStringLiteral("primary"));
    repolish(m_connect);
    m_ports->setEnabled(true);
    m_refresh->setEnabled(true);
    setChipState(QStringLiteral("stop"), tr("OFFLINE"));
    setLinkChip(QStringLiteral("#64748b"), tr("not connected"));
    m_remoteAct->setChecked(false);
    const bool onScope = m_stack->currentIndex() == 0;
    for (QPushButton *b : {m_run, m_arm, m_center, m_force, m_autoscale}) {
        b->setEnabled(false);
        b->setVisible(onScope);
    }
    m_saveMenu->setEnabled(false);
    m_shotAct->setEnabled(false);
    m_remoteAct->setEnabled(false);
    m_deviceAct->setEnabled(false);
    m_mode->setEnabled(false);
    m_meterMode.clear();
    m_dmm->setActive(false);
    m_gen->setActive(false);
    m_capTimer->stop();
    m_modePoll->stop();
    m_modeSwitching = false;
    if (m_parTried && !m_parKnown)
        m_parOurs = true; // an unanswered ON (it can re-enumerate the meter): ours on the next link
    m_parallel = m_parTried = m_parKnown = m_leaving = false;
    m_modeWant.clear();
    m_dmm->setPrefixed(false);
    updateModeTip();
    m_analysis->reset();
    m_analysisAct->setEnabled(false);
    m_menus->reset();
    m_menusAct->setEnabled(false);
    m_capsShown.clear();
    if (!m_plcLiveActive && !(m_netActive && m_netSerial) && !m_userClose && m_autoReAct->isChecked())
        m_reTimer->start();
    if (m_quitting)
        QTimer::singleShot(0, this, &QWidget::close);
    m_controls->setOnline(false);
    m_horiz->setOnline(false);
    m_meas->setOnline(false);
    applySwap(false);
    m_view->setTrigger(1, 0.0, false);
    m_statLed->setText(QStringLiteral("<span style=\"color:#64748b\">&#9679;</span>"));
    m_statTrig->setText(tr("offline"));
    m_statAcq->clear();
    m_statCore->clear();
    if (m_plcLiveActive) {
        updatePlcLiveControls();
        if (m_plcLiveWaitingForClose) {
            m_plcLiveWaitingForClose = false;
            if (m_plcLiveStopping) finishPlcLive(true);
            else m_plcLiveProcess->start();
        }
    }
    if (m_netActive && m_netSerial) {
        updateNetControls();
        if (m_netWaiting) {
            m_netWaiting = false;
            if (m_net->stopping()) m_net->cancelPending();
            else m_net->launch(m_netProgram, m_netArguments, m_netWorkingDirectory);
        }
    }
}

void MainWindow::updateVoltageView()
{
    for (int c = 0; c < 2; ++c) {
        double scale = 0.0, offset = 0.0;
        if (m_view->channelMap(c, scale, offset))
            m_controls->setVoltageView(c + 1, scale, m_view->verticalZoom(c));
    }
}

void MainWindow::requestVoltageOptimization(int channel)
{
    if (channel < 1 || channel > 2) return;
    if (m_voltageOptimization[0].pending || m_voltageOptimization[1].pending) {
        statusBar()->showMessage(tr("Wait for the current Optimize capture to finish."), 5000);
        return;
    }
    if (!m_online || m_meterMode != QLatin1String("SCOP") || m_plcLiveActive || (m_netActive && m_netSerial) || m_modeSwitching
        || (m_cal && (m_cal->isVisible() || m_cal->restoring()))) {
        statusBar()->showMessage(tr("Optimize needs an idle control connection in Scope mode."), 6000);
        return;
    }
    double minimum = 0.0, maximum = 0.0;
    if (!m_view->displayedVoltageBounds(channel - 1, minimum, maximum)) {
        statusBar()->showMessage(tr("Optimize: no visible channel data yet."), 5000);
        return;
    }
    auto &pending = m_voltageOptimization[channel - 1];
    pending.pending = true;
    pending.confirmed = false;
    pending.single = !m_acqRunning;
    pending.previousSequence = m_view->frame().seq;
    pending.deadline->start(15000);
    m_controls->setOptimizePending(channel, true);
    statusBar()->showMessage(tr("Optimizing %1 for the visible voltage range...").arg(theme::channelName(channel - 1)), 15000);
    emit wantVoltageOptimization(channel, minimum, maximum);
}

void MainWindow::checkVoltageOptimizationFrame(const WaveFrame &frame)
{
    // Held samples can be redrawn using new settings without being reacquired.
    // Require a new sequence as well as read-back settings before removing zoom.
    if (frame.settled && m_view->hasFrame() && m_view->frame().seq == frame.seq) {
        for (int c = 0; c < 2; ++c) {
            auto &p = m_voltageOptimization[c];
            const auto &cf = frame.ch[c];
            if (!p.pending || !p.confirmed || frame.seq < 0 || frame.seq <= p.previousSequence || !cf.valid) continue;
            if (!std::isfinite(cf.vdiv) || cf.vdiv <= 0.0 || !std::isfinite(cf.offs)) continue;
            // PRE includes analogue calibration; nominal V/div and PRE-derived
            // V/div differ slightly (about 1.7% on the measured ZT703S).
            if (std::abs(cf.vdiv - p.scale) > p.scale * .05
                || std::abs(cf.offs - p.offset) > p.scale * .11) continue;
            p.pending = false;
            p.deadline->stop();
            m_controls->setOptimizePending(c + 1, false);
            m_view->resetVerticalView(c);
            statusBar()->showMessage(tr("%1 optimized: new capture at %2/div.").arg(theme::channelName(c), fmt::volts(p.scale)), 7000);
        }
    }
    updateVoltageView();
}

void MainWindow::cancelVoltageOptimizations()
{
    for (int c = 0; c < 2; ++c) {
        auto &p = m_voltageOptimization[c];
        p.pending = false;
        if (p.deadline) p.deadline->stop();
        m_controls->setOptimizePending(c + 1, false);
    }
}

void MainWindow::applySwap(bool on)
{
    if (on == theme::channelsSwapped())
        return;
    theme::setChannelsSwapped(on);
    m_controls->relabelChannels();
    m_meas->relabel();
    m_view->channelsRelabeled(); // the strip follows through its own poll
}

void MainWindow::setStatusTele(double srat, int mdep, double coreHz, int known)
{
    QStringList acq;
    if ((known & (1 << DeviceState::YSrat)) && srat > 0.0) {
        const double a = srat;
        acq << (a >= 1e6   ? QStringLiteral("%1 MS/s").arg(a / 1e6, 0, 'f', 1)
                : a >= 1e3 ? QStringLiteral("%1 kS/s").arg(a / 1e3, 0, 'f', 1)
                           : QStringLiteral("%1 S/s").arg(a, 0, 'f', 0));
    }
    if ((known & (1 << DeviceState::YMdep)) && mdep > 0)
        acq << (mdep >= 1024 && mdep % 1024 == 0 ? QStringLiteral("%1K").arg(mdep / 1024)
                                                 : QString::number(mdep))
                   + tr(" pts");
    if ((known & (1 << DeviceState::YSrat)) && srat > 0.0)
        acq << fmt::seconds(1.0 / srat) + tr("/pt");
    m_statAcq->setText(acq.join(QStringLiteral(", ")));
    if (known & (1 << DeviceState::YPerf)) {
        const bool ok = std::abs(coreHz - 200e6) <= 0.5;
        m_statCore->setText(QStringLiteral("core <b style=\"color:%1\">%2 MHz</b>")
                                .arg(ok ? QStringLiteral("#e2e8f0") : QStringLiteral("#f87171"))
                                .arg(coreHz / 1e6, 0, 'f', 0));
    } else {
        m_statCore->clear();
    }
}

void MainWindow::onAcqStatus(const QString &stat)
{
    if (!m_online)
        return;
    // TRIG:STAT? -> chip states. AUTO = Auto sweep running untriggered.
    m_acqRunning = !stat.startsWith(QLatin1String("STOP"));
    if (stat.startsWith(QLatin1String("TD")))
        setChipState(QStringLiteral("ok"), tr("TRIGGERED"));
    else if (stat.startsWith(QLatin1String("WAIT")))
        setChipState(QStringLiteral("wait"), tr("WAITING"));
    else if (stat.startsWith(QLatin1String("AUTO")))
        setChipState(QStringLiteral("wait"), tr("AUTO"));
    else if (stat.startsWith(QLatin1String("RUN")))
        setChipState(QStringLiteral("ok"), tr("RUNNING"));
    else if (stat.startsWith(QLatin1String("ROLL")))
        setChipState(QStringLiteral("ok"), tr("ROLL")); // Pump-made state
    else
        setChipState(QStringLiteral("stop"), tr("STOP"));
    // Status bar: LED green when triggered, amber waiting/auto, gray else.
    const QString led = stat.startsWith(QLatin1String("TD"))      ? QStringLiteral("#4ade80")
                        : stat.startsWith(QLatin1String("WAIT"))
                                || stat.startsWith(QLatin1String("AUTO"))
                            ? QStringLiteral("#fbbf24")
                            : QStringLiteral("#64748b");
    m_statLed->setText(QStringLiteral("<span style=\"color:%1\">&#9679;</span>").arg(led));
    m_statTrig->setText(QStringLiteral("<b>%1</b>").arg(m_chip->text()));
    const QString cls = m_acqRunning ? QStringLiteral("primary") : QStringLiteral("stop");
    const QString text = stat.startsWith(QLatin1String("WAIT")) ? tr("Armed")
                         : m_acqRunning                        ? tr("Run")
                                                               : tr("Stopped");
    if (m_run->text() != text || m_run->property("cls").toString() != cls) {
        m_run->setText(text);
        m_run->setProperty("cls", cls);
        repolish(m_run);
    }
}

void MainWindow::onFailed(const QString &what)
{
    cancelVoltageOptimizations();
    if (m_plcLiveActive || (m_netActive && m_netSerial)) return;
    setChipState(QStringLiteral("wait"), tr("ERROR"));
    setLinkChip(QStringLiteral("#f87171"), tr("link error"));
    const QString w = what.toLower();
    const bool denied = w.contains(QLatin1String("denied"));
#ifdef Q_OS_WIN
    const bool busy = denied || w.contains(QLatin1String("busy")) || w.contains(QLatin1String("in use"));
#else
    // Unix: denied is the device node's permissions; Qt says "locking" when another program has it.
    const bool busy = w.contains(QLatin1String("busy")) || w.contains(QLatin1String("in use"))
                      || w.contains(QLatin1String("lock"));
    if (denied && !busy)
        statusBar()->showMessage(tr("No permission for the port: add your user to the dialout group (see README)"), 15000);
    else
#endif
        statusBar()->showMessage(busy ? tr("Port in use by another program") : what, 8000);
    if (!m_userClose && m_autoReAct->isChecked())
        m_reTimer->start();
}

void MainWindow::onPumpReply(int tag, const QString &text, const QByteArray &raw)
{
    if (m_plcLiveActive || (m_netActive && m_netSerial)) return;
    if (tag == 1) {
        saveScreenshot(raw);
    } else if (tag == 2) {
        const QSignalBlocker block(m_remoteAct);
        m_remoteAct->setChecked(text.startsWith(QLatin1Char('1')));
    } else if (tag == 3) {
        const QString t = text.trimmed().toUpper();
        if (t.startsWith(QLatin1String("DMM")))
            setMeterMode(QStringLiteral("DMM"));
        else if (t.startsWith(QLatin1String("GEN")))
            setMeterMode(QStringLiteral("GEN"));
        else
            setMeterMode(QStringLiteral("SCOP"));
    } else if (tag == 5) {
        // The 2 s poll: only a clear answer moves the page (a NAN or a stray line does not).
        const QString t = text.trimmed().toUpper();
        if (t == QLatin1String("SCOP") || t == QLatin1String("DMM") || t == QLatin1String("GEN")) {
            setMeterMode(t);
            if (t == m_modeWant || (!m_modeWant.isEmpty() && m_modeWantClock.elapsed() > 10000)) // DMM power-on waits
                m_modeWant.clear();
            if (!m_modeSwitching && m_modeWant.isEmpty()) { // a switch that never reached the meter: show the real mode
                const QSignalBlocker b(m_mode);
                m_mode->setCurrentIndex(qMax(0, m_mode->findData(t)));
            }
        }
    } else if (tag == 6) {
        if (m_leaving)
            return; // a late reply must not send SYST:PAR ON again
        const QString t = text.trimmed();
        if (t == QLatin1String("1")) { // on (by us, or left on): follow it whatever the option says
            m_parKnown = true;
            if (!m_parallel)
                onTraffic(QStringLiteral(". parallel mode: mode changes keep the link"));
            m_parallel = true;
            m_parOurs = m_parOurs || m_parTried; // ours, on this link or a lost one (else found on)
            m_dmm->setPrefixed(true); // unprefixed DMM commands follow the session's profile only
            updateModeTip();
        } else if (t == QLatin1String("0")) {
            if (m_parallel) { // turned off elsewhere: a later ON is not ours
                m_parallel = m_parOurs = false;
                m_parKnown = true;
                m_dmm->setPrefixed(false);
                updateModeTip();
                onTraffic(QStringLiteral(". parallel mode off"));
                return;
            }
            if (m_parTried && ++m_parZeros < 3)
                return; // a reply to an ask sent before our ON; the poll asks again
            if (m_parTried || !m_parAct->isChecked()) {
                m_parKnown = true; // off, or our ON was refused
                m_parOurs = false;
                return;
            }
            // From the DMM profile the meter may re-enumerate: only with auto-reconnect to follow.
            // Mode not known yet: the 2 s poll asks again.
            if (m_meterMode.isEmpty())
                return;
            if (m_meterMode != QLatin1String("SCOP") && !m_autoReAct->isChecked()) {
                m_parKnown = true;
                m_parOurs = false;
                return;
            }
            m_parTried = true;
            m_parAsks = 1; // the poll retries the re-ask too
            m_parZeros = 0;
            emit wantSet(QStringLiteral("SYST:PAR ON"));
            emit wantRequest(6, QStringLiteral("SYST:PAR?"), false);
        } else if (!m_parKnown) {
            m_parKnown = true; // NAN: not served (the client drains its -113 itself)
        }
    } else if (tag == 4) {
        DeviceCaps caps;
        caps.parseCap(text);
        if (caps.cap) { // else the retry asks again; a stray line must not undo the pump's caps
            m_capTimer->stop();
            onCaps(caps);
        } else if (text.trimmed() == QLatin1String("NAN")) {
            m_capTimer->stop(); // not served: firmware without SYST:CAP? may still have SYST:CAL
            emit wantRequest(7, QStringLiteral("SYST:CAL:STAT?"), false);
        }
    } else if (tag == 7) {
        // "kind,state,result,percent,run...": the zero and gain starts are served.
        static const QRegularExpression kStat(QStringLiteral("^[A-Z]+,[A-Z]+,"));
        if (m_cal && kStat.match(text.trimmed()).hasMatch())
            m_cal->setCalCaps({QStringLiteral("ZERO"), QStringLiteral("GAIN")});
    } else if (tag >= DmmPanel::kTagFirst && tag <= DmmPanel::kTagLast) {
        m_dmm->onReply(tag, text);
    } else if (tag >= GenPanel::kTagFirst && tag <= GenPanel::kTagLast) {
        m_gen->onReply(tag, text);
    } else if ((tag >= AnalysisPanel::kTagFirst && tag <= AnalysisPanel::kTagLast)
               || (tag >= AnalysisPanel::kSetupFirst && tag <= AnalysisPanel::kSetupLast)) {
        m_analysis->onReply(tag, text, raw);
    } else if (tag >= MenuPanel::kTagFirst && tag <= MenuPanel::kTagLast) {
        m_menus->onReply(tag, text);
    } else if (tag >= CalWizard::kTagFirst && tag <= CalWizard::kTagLast) {
        m_cal->onReply(tag, text, raw);
    } else if (tag >= 60 && tag < 60 + m_infoVals.size()) {
        // ", " so the label can wrap the long comma lists (PERF, BOOT).
        QString t = text;
        t.replace(QLatin1Char(','), QLatin1String(", "));
        m_infoVals.at(tag - 60)->setText(t.isEmpty() ? QStringLiteral("--") : t);
        if (m_info)
            m_info->adjustSize(); // grow for the wrapped lines

    }
}

void MainWindow::onCaps(const DeviceCaps &caps)
{
    if (m_plcLiveActive || (m_netActive && m_netSerial)) return;
    m_analysis->setAvailable(caps.spec, caps.bode, caps.bodeCtl);
    const auto has = [&caps](const char *kind) { return caps.data.contains(QLatin1String(kind)); };
    m_menus->setAvailable(has("CONT"), has("MENU"), has("LOOKS"));
    m_menusAct->setEnabled(has("CONT"));
    updateMenus();
    m_analysisAct->setEnabled(caps.spec || caps.bode);
    if (caps.cap)
        m_capsModel = caps.model;
    if (m_cal)
        m_cal->setCalCaps(caps.cal);
    if (caps.cap && caps.model + caps.fw != m_capsShown) {
        m_capsShown = caps.model + caps.fw;
        statusBar()->showMessage(tr("%1, OpenOSC %2").arg(caps.model, caps.fw), 6000);
    }
    updateAnalysis();
}

void MainWindow::updateAnalysis()
{
    if (m_cal)
        m_cal->setLink(m_online && m_meterMode == QLatin1String("SCOP"),
                       !m_capsModel.isEmpty()                        ? m_capsModel
                       : m_idn.contains(QLatin1String("ZT703S"))     ? QStringLiteral("ZT703S")
                       : m_idn.contains(QLatin1String("ZT706S"))     ? QStringLiteral("ZT706S")
                                                                     : QString());
    if (!m_analysis)
        return;
    m_analysis->setActive(m_online && m_meterMode == QLatin1String("SCOP") && m_analysisShown
                          && m_analysisAct->isEnabled());
}

void MainWindow::updateMenus()
{
    if (m_menus)
        m_menus->setActive(m_online && m_menusShown && m_menusAct->isEnabled());
}

void MainWindow::setMeterMode(const QString &mode)
{
    m_modeTimer->stop();
    if (!m_online || mode == m_meterMode)
        return;
    const bool scope = mode == QLatin1String("SCOP");
    if (!scope && !m_clean && m_stack->currentIndex() == 0)
        m_normalState = saveState();
    m_meterMode = mode;
    {
        const QSignalBlocker b(m_mode);
        m_mode->setCurrentIndex(qMax(0, m_mode->findData(mode)));
    }
    // Scope-only buttons are hidden on the DMM and GEN pages, not just
    // disabled: the QSS primary style made a disabled Run look live (test
    // pass 1, bug 3) and the bar ran out of room (bug 2).
    for (QPushButton *b : {m_run, m_arm, m_center, m_force, m_autoscale}) {
        b->setEnabled(scope);
        b->setVisible(scope);
    }
    m_saveMenu->setEnabled(scope);
    m_controls->setOnline(scope);
    m_horiz->setOnline(scope);
    m_leftDock->setVisible(scope);
    m_dmm->setActive(mode == QLatin1String("DMM"));
    m_gen->setActive(mode == QLatin1String("GEN"));
    m_stack->setCurrentIndex(scope ? 0 : mode == QLatin1String("DMM") ? 1 : 2);
    updateAnalysis();
    if (m_menus)
        m_menus->refresh(); // rows come and go with the mode
    if (scope) {
        emit wantPumpStart();
    } else {
        emit wantPumpStop(); // the link may have stayed up: no scope traffic in DMM/GEN
        setChipState(QStringLiteral("ok"), mode == QLatin1String("DMM") ? tr("DMM") : tr("GEN"));
        m_statTrig->setText(QStringLiteral("<b>%1</b>").arg(m_chip->text()));
    }
}

void MainWindow::saveCsv(bool whole)
{
    if (whole ? !m_view->hasRecord() : !m_view->hasFrame()) {
        statusBar()->showMessage(whole ? tr("No whole record fetched yet") : tr("No frame yet"),
                                 6000);
        return;
    }
    const WaveFrame f = whole ? m_view->record() : m_view->frame(); // copy: frames keep coming
    // One time column when the channels share their sampling (always the
    // case for one SNAP lease), one per channel otherwise.
    QList<int> chans;
    for (int c = 0; c < 2; ++c)
        if (f.ch[c].valid && !f.ch[c].v.isEmpty())
            chans << c;
    if (chans.isEmpty()) {
        statusBar()->showMessage(tr("The frame holds no channel data"), 6000);
        return;
    }
    const QString dir = QStandardPaths::writableLocation(QStandardPaths::DocumentsLocation);
    const QString def = QDir(dir).filePath(
        QStringLiteral("zoyi_%1_%2.csv")
            .arg(whole ? QStringLiteral("record") : QStringLiteral("frame"),
                 QDateTime::currentDateTime().toString(QStringLiteral("yyyyMMdd_HHmmss"))));
    const QString path = QFileDialog::getSaveFileName(
        this, whole ? tr("Save whole record") : tr("Save shown frame"), def, tr("CSV (*.csv)"));
    if (path.isEmpty())
        return;
    QFile file(path);
    if (!file.open(QIODevice::WriteOnly | QIODevice::Text)) {
        statusBar()->showMessage(tr("Could not write %1").arg(path), 8000);
        return;
    }
    QTextStream out(&file);
    const ChannelFrame &a = f.ch[chans.first()];
    bool shared = true;
    for (int c : chans) {
        const ChannelFrame &b = f.ch[c];
        if (b.v.size() != a.v.size() || std::abs(b.xinc - a.xinc) > 1e-15
            || std::abs(b.xorig - a.xorig) > 1e-12)
            shared = false;
    }
    out << "# ZOYI " << (whole ? "whole record" : "shown frame") << ", "
        << QDateTime::currentDateTime().toString(Qt::ISODate) << ", timebase "
        << QString::number(f.scal, 'g', 6) << " s/div, seq " << f.seq << '\n';
    QStringList head;
    if (shared)
        head << QStringLiteral("time_s");
    for (int c : chans) {
        if (!shared)
            head << QStringLiteral("time%1_s").arg(c + 1);
        if (f.ch[c].isPeak())
            head << QStringLiteral("ch%1_min_V").arg(c + 1)
                 << QStringLiteral("ch%1_max_V").arg(c + 1);
        else
            head << QStringLiteral("ch%1_V").arg(c + 1);
    }
    out << head.join(QLatin1Char(',')) << '\n';
    int rows = 0;
    for (int c : chans)
        rows = qMax(rows, int(f.ch[c].v.size()));
    for (int i = 0; i < rows; ++i) {
        QStringList cells;
        if (shared)
            cells << QString::number(a.xorig + i * a.xinc, 'g', 12);
        for (int c : chans) {
            const ChannelFrame &ch = f.ch[c];
            const bool have = i < ch.v.size();
            if (!shared)
                cells << (have ? QString::number(ch.xorig + i * ch.xinc, 'g', 12) : QString());
            cells << (have ? QString::number(ch.v.at(i), 'g', 7) : QString());
            if (ch.isPeak())
                cells << (have ? QString::number(ch.vHi.at(i), 'g', 7) : QString());
        }
        out << cells.join(QLatin1Char(',')) << '\n';
    }
    out.flush();
    statusBar()->showMessage(tr("Saved %1 rows to %2").arg(rows).arg(path), 8000);
}

QString MainWindow::plcCaptureDirectory() const
{
    return QDir(QStandardPaths::writableLocation(QStandardPaths::DocumentsLocation))
        .filePath(QStringLiteral("Zoyi PLC PoC captures"));
}

void MainWindow::showPlcPanel()
{
    m_plcDock->show();
    m_plcDock->raise();
    // Let QMainWindow apply a saved dock layout before assessing its usable
    // size. A narrow or vertically split side dock cannot show the live table.
    QTimer::singleShot(0, this, [this] {
        if (!m_plcDock->isVisible()) return;
        if (m_plcDock->width() < 600 || m_plcDock->height() < 600) {
            QScreen *target = m_plcDock->isFloating() ? m_plcDock->screen() : screen();
            if (!target) target = QGuiApplication::primaryScreen();
            const QRect available = target ? target->availableGeometry().adjusted(12, 12, -12, -12)
                                           : QRect(0, 0, 1000, 800);
            m_plcDock->setFloating(true);
            const QSize decoration = m_plcDock->frameGeometry().size() - m_plcDock->size();
            m_plcDock->resize(qMin(950, qMax(1, available.width() - decoration.width())),
                              qMin(750, qMax(1, available.height() - decoration.height())));
            const QSize frame = m_plcDock->frameGeometry().size();
            const QPoint center = frameGeometry().center();
            m_plcDock->move(qBound(available.left(), center.x() - frame.width() / 2,
                                    qMax(available.left(), available.right() - frame.width() + 1)),
                             qBound(available.top(), center.y() - frame.height() / 2,
                                    qMax(available.top(), available.bottom() - frame.height() + 1)));
        }
        m_plcDock->raise();
        if (m_plcDock->isFloating()) m_plcDock->activateWindow();
    });
}

QStringList MainWindow::plcLiveArguments(const QString &appDir, const QString &port, int channel, const QString &output)
{
    return {QStringLiteral("-u"), QDir(appDir).filePath(QStringLiteral("plc_poc/live_session.py")),
            QStringLiteral("--port"), port, QStringLiteral("--channel"), QString::number(channel + 1),
            QStringLiteral("--output"), output, QStringLiteral("--decoder-dir"),
            QDir(appDir).filePath(QStringLiteral("plc_poc/hpgp-emis-rx"))};
}

QStringList MainWindow::plcReplayArguments(const QString &appDir, const QString &input, const QString &output)
{
    return {QStringLiteral("-u"), QDir(appDir).filePath(QStringLiteral("plc_poc/replay_session.py")),
            QStringLiteral("--input"), input, QStringLiteral("--output"), output};
}

void MainWindow::startPlcReplay()
{
    if (m_plcLiveActive || m_plcReplayActive || m_netActive) return;
    const QString input = QFileDialog::getOpenFileName(this, tr("Open PLC / HLC packet capture"),
        QSettings().value(QStringLiteral("plc/replayDirectory"), plcCaptureDirectory()).toString(),
        tr("Packet captures and event logs (*.pcap *.pcapng *.jsonl);;All files (*)"));
    if (input.isEmpty()) return;
    QSettings().setValue(QStringLiteral("plc/replayDirectory"), QFileInfo(input).absolutePath());
    startPlcReplayFile(input);
}

void MainWindow::startPlcReplayFile(const QString &input, bool demo)
{
    if (m_plcLiveActive || m_plcReplayActive || m_netActive) return;
    const QString appDir = QCoreApplication::applicationDirPath();
    if (!QFileInfo::exists(QDir(appDir).filePath(QStringLiteral("plc_poc/replay_session.py"))) || !QFileInfo::exists(input)) {
        m_plcLiveStatus->setText(tr("Capture reader or input file missing. Keep the plc_poc folder beside zoyi_gui.exe."));
        return;
    }
    if (!QDir().mkpath(plcCaptureDirectory())) {
        m_plcLiveStatus->setText(tr("Could not create the saved-captures folder."));
        return;
    }
    m_plcLiveOutput = QDir(plcCaptureDirectory()).filePath(QStringLiteral("replay_%1_%2")
        .arg(QDateTime::currentDateTimeUtc().toString(QStringLiteral("yyyyMMdd_HHmmss_zzz")),
             QUuid::createUuid().toString(QUuid::Id128).left(8)));
    QStringList arguments = plcReplayArguments(appDir, input, m_plcLiveOutput);
    if (demo) arguments << QStringLiteral("--demo");
    beginPlcReplay(QStringLiteral("python"), arguments);
}

void MainWindow::beginPlcReplay(const QString &program, const QStringList &arguments)
{
    if (m_plcLiveActive || m_plcReplayActive || m_netActive) return;
    m_plcReplayActive = true;
    m_plcReplayStopping = m_plcReplayCloseAfter = m_plcReplaySawStopped = false;
    m_plcProtocolDemo = arguments.contains(QStringLiteral("--demo"));
    ++m_plcReplayGeneration;
    m_plcLiveBuffer.clear();
    m_plcLiveDropLine = false;
    m_plcProtocolMessages = 0;
    m_plcProtocolTable->setRowCount(0);
    m_plcProtocolDetails->clear();
    m_plcProtocolCount->setText(m_plcProtocolDemo ? tr("SYNTHETIC DEMO — examples from a file, not live charging traffic.")
                                               : tr("Reading a saved capture. Packet times come from the capture file."));
    m_plcLiveCaptured = m_plcLiveVerified = m_plcLiveHeaders = 0;
    m_plcLiveTable->setRowCount(0);
    m_plcLiveDetails->clear();
    m_plcTabs->setCurrentIndex(0);
    m_plcNext->setChecked(false);
    m_plcContinuous->setChecked(false);
    updatePlcLiveControls();
    m_plcLiveStatus->setText(tr("Reading saved capture; scope connection remains available."));
    m_plcReplayProcess->setProgram(program);
    m_plcReplayProcess->setArguments(arguments);
    m_plcReplayProcess->start();
}

void MainWindow::stopPlcReplay()
{
    if (!m_plcReplayActive || m_plcReplayStopping) return;
    m_plcReplayStopping = true;
    updatePlcLiveControls();
    m_plcLiveStatus->setText(tr("Stopping capture reader..."));
    if (m_plcReplayProcess->state() == QProcess::Running) m_plcReplayProcess->write("STOP\n");
    // This process only reads saved files; unlike live acquisition it owns no USB
    // state to restore. Bound shutdown even if a damaged capture stalls a parser.
    const unsigned generation = m_plcReplayGeneration;
    QTimer::singleShot(5000, this, [this, generation] {
        if (!m_plcReplayActive || m_plcReplayGeneration != generation) return;
        m_plcReplayProcess->terminate();
        QTimer::singleShot(1000, this, [this, generation] {
            if (m_plcReplayActive && m_plcReplayGeneration == generation) m_plcReplayProcess->kill();
        });
    });
}

void MainWindow::finishPlcReplay(bool completed)
{
    if (!m_plcReplayActive) return;
    m_plcReplayActive = false;
    updatePlcLiveControls();
    m_plcLiveStatus->setText(completed && !m_plcReplayStopping
        ? tr("Capture reader finished: %1 protocol messages. Details and results remain available.").arg(m_plcProtocolMessages)
        : tr("Capture reader stopped before completion. %1 protocol messages retained; see the log for details.").arg(m_plcProtocolMessages));
    if (m_plcReplayCloseAfter) QTimer::singleShot(0, this, &QWidget::close);
}

void MainWindow::startPlcLive()
{
    if (m_plcLiveActive || m_plcReplayActive || m_netActive) return;
    if (m_voltageOptimization[0].pending || m_voltageOptimization[1].pending) {
        m_plcLiveStatus->setText(tr("Wait for Optimize to finish before starting live monitoring."));
        return;
    }
    if (!m_online || m_port.isEmpty()) {
        m_plcLiveStatus->setText(tr("Connect the scope first so the live monitor can use that exact USB port."));
        return;
    }
    if (m_modeSwitching || m_leaving || (m_cal && (m_cal->isVisible() || m_cal->restoring()))) {
        m_plcLiveStatus->setText(tr("Finish the mode change or calibration before starting live monitoring."));
        return;
    }
    const QString appDir = QCoreApplication::applicationDirPath();
    if (!QFileInfo::exists(QDir(appDir).filePath(QStringLiteral("plc_poc/live_session.py"))) ||
        !QFileInfo::exists(QDir(appDir).filePath(QStringLiteral("plc_poc/hpgp-emis-rx")))) {
        m_plcLiveStatus->setText(tr("Live backend files missing. Keep the plc_poc folder beside zoyi_gui.exe."));
        return;
    }
    if (!QDir().mkpath(plcCaptureDirectory())) {
        m_plcLiveStatus->setText(tr("Could not create the saved-captures folder."));
        return;
    }
    // The backend creates this unique session directory and records all settings and events.
    m_plcLiveOutput = QDir(plcCaptureDirectory()).filePath(QStringLiteral("live_%1_%2")
        .arg(QDateTime::currentDateTimeUtc().toString(QStringLiteral("yyyyMMdd_HHmmss_zzz")),
             QUuid::createUuid().toString(QUuid::Id128).left(8)));
    beginPlcLive(QStringLiteral("python"), plcLiveArguments(appDir, m_port, m_plcChannel->currentData().toInt(), m_plcLiveOutput), m_port);
}

void MainWindow::beginPlcLive(const QString &program, const QStringList &arguments, const QString &port)
{
    if (m_plcLiveActive || m_plcReplayActive || m_netActive) return;
    m_plcLivePort = port;
    m_plcLiveReconnect = m_online;
    m_plcLiveActive = m_plcLiveWaitingForClose = true;
    m_plcLiveStopping = m_plcLiveRestored = m_plcLiveSawStopped = m_plcLiveDropLine = m_plcLiveCloseAfter = false;
    m_plcLiveBuffer.clear();
    m_plcLiveCaptured = m_plcLiveVerified = m_plcLiveHeaders = 0;
    m_plcLiveTable->setRowCount(0);
    m_plcLiveDetails->clear();
    m_plcProtocolMessages = 0;
    m_plcProtocolDemo = false;
    m_plcProtocolTable->setRowCount(0);
    m_plcProtocolDetails->clear();
    m_plcProtocolCount->setText(tr("Waiting for SLAC or ISO 15118 traffic. Missing packets or encryption can prevent decoding."));
    m_plcLiveProcess->setProgram(program);
    m_plcLiveProcess->setArguments(arguments);
    m_plcNext->setChecked(false);
    m_plcContinuous->setChecked(false);
    m_userClose = true;
    m_online = false;
    m_reTimer->stop();
    m_modeTimer->stop();
    m_capTimer->stop();
    m_modePoll->stop();
    m_dmm->setActive(false);
    m_gen->setActive(false);
    m_controls->setOnline(false);
    m_horiz->setOnline(false);
    m_meas->setOnline(false);
    m_analysis->setActive(false);
    m_menus->setActive(false);
    m_mode->setEnabled(false);
    updatePlcLiveControls();
    m_plcLiveStatus->setText(tr("Releasing %1 for live capture...").arg(port));
    m_plcLog->appendPlainText(tr("Starting live PLC / HLC monitor on %1. Session: %2").arg(port, m_plcLiveOutput));
    // Both calls are queued to the same worker. Python starts only after closed(),
    // so buffered frame requests cannot overlap the new serial owner.
    emit wantPumpStop();
    emit wantClose();
}

void MainWindow::updatePlcLiveControls()
{
    const bool active = m_plcLiveActive;
    const bool busy = active || m_plcReplayActive || m_netActive;
    m_plcLiveStart->setEnabled(!busy);
    m_plcReplay->setEnabled(!busy);
    m_plcDemo->setEnabled(!busy);
    m_plcLiveStop->setEnabled((active && !m_plcLiveStopping) || (m_plcReplayActive && !m_plcReplayStopping));
    m_plcLiveStop->setText(m_plcReplayActive ? tr("Stop reading") : tr("Stop and restore"));
    m_plcChannel->setEnabled(!busy);
    m_plcNext->setEnabled(!busy);
    m_plcContinuous->setEnabled(!busy);
    m_plcHighpass->setEnabled(!busy);
    m_plcBeacon->setEnabled(!busy);
    m_connect->setEnabled(!active);
    m_ports->setEnabled(!active && !m_online);
    m_refresh->setEnabled(!active && !m_online);
    m_autoReAct->setEnabled(!active);
    m_parAct->setEnabled(!active);
    if (active) {
        setChipState(QStringLiteral("wait"), tr("PLC LIVE"));
        setLinkChip(QStringLiteral("#fbbf24"), tr("%1: live monitor").arg(m_plcLivePort));
    }
    updateNetControls();
}

void MainWindow::stopPlcLive()
{
    if (!m_plcLiveActive || m_plcLiveStopping) return;
    m_plcLiveStopping = true;
    updatePlcLiveControls();
    m_plcLiveStatus->setText(tr("Stopping capture and restoring scope settings..."));
    if (m_plcLiveProcess->state() == QProcess::Running) m_plcLiveProcess->write("STOP\n");
    // If Starting, the started() callback sends STOP. If waiting for the old
    // serial owner, onClosed cancels launch and reconnects without changing settings.
    m_plcLiveStopNotice->start(45000);
}

void MainWindow::finishPlcLive(bool safeToReconnect)
{
    if (!m_plcLiveActive) return;
    m_plcLiveStopNotice->stop();
    m_plcLiveActive = m_plcLiveWaitingForClose = false;
    for (int row = 0; row < m_plcLiveTable->rowCount(); ++row) {
        auto *state = m_plcLiveTable->item(row, 2);
        if (state->text() != tr("Queued") && state->text() != tr("Decoding")) continue;
        state->setText(tr("Saved for later"));
        auto *first = m_plcLiveTable->item(row, 0);
        QJsonObject details = QJsonDocument::fromJson(first->data(Qt::UserRole).toString().toUtf8()).object();
        details.insert(QStringLiteral("decode_deferred_at_session_end"), true);
        first->setData(Qt::UserRole, QString::fromUtf8(QJsonDocument(details).toJson(QJsonDocument::Indented)));
        if (m_plcLiveTable->currentRow() == row) m_plcLiveDetails->setPlainText(first->data(Qt::UserRole).toString());
    }
    updatePlcLiveControls();
    m_plcLiveStatus->setText(safeToReconnect
        ? tr("Live stopped. Saved %1 captures; %2 header CRCs OK; %3 complete Beacons verified; %4 protocol messages.")
            .arg(m_plcLiveCaptured).arg(m_plcLiveHeaders).arg(m_plcLiveVerified).arg(m_plcProtocolMessages)
        : tr("Live stopped without confirmed scope restoration. Inspect the scope settings before reconnecting. All saved files remain available."));
    setChipState(QStringLiteral("stop"), tr("OFFLINE"));
    setLinkChip(QStringLiteral("#64748b"), tr("not connected"));
    if (m_plcLiveCloseAfter) {
        QTimer::singleShot(0, this, &QWidget::close);
    } else if (safeToReconnect && m_plcLiveReconnect) {
        m_userClose = false;
        // Even with auto-reconnect disabled, Start/Stop returns the exact link
        // it borrowed. No retry timer runs while the backend owns that port.
        emit wantOpen(m_plcLivePort);
    }
}

void MainWindow::readPlcLive(const QByteArray &bytes)
{
    m_plcLiveBuffer.append(bytes);
    for (;;) {
        const qsizetype end = m_plcLiveBuffer.indexOf('\n');
        if (end < 0) break;
        const QByteArray line = m_plcLiveBuffer.left(end).trimmed();
        m_plcLiveBuffer.remove(0, end + 1);
        if (m_plcLiveDropLine || line.size() > 1024 * 1024) {
            m_plcLiveDropLine = false;
            continue;
        }
        if (line.isEmpty()) continue;
        QJsonParseError error;
        const QJsonDocument document = QJsonDocument::fromJson(line, &error);
        if (error.error != QJsonParseError::NoError || !document.isObject()) {
            m_plcLog->appendPlainText(tr("Ignored malformed live backend event."));
            continue;
        }
        handlePlcLiveEvent(document.object());
    }
    if (m_plcLiveBuffer.size() > 1024 * 1024) {
        m_plcLiveBuffer.clear();
        m_plcLiveDropLine = true;
        m_plcLog->appendPlainText(tr("Ignored oversized live backend event."));
    }
}

void MainWindow::handlePlcLiveEvent(const QJsonObject &event)
{
    const QString type = event.value(QStringLiteral("type")).toString();
    if (type == QStringLiteral("protocol")) {
        handlePlcProtocolEvent(event);
        return;
    }
    if (type == QStringLiteral("stopped")) {
        if (m_plcReplayActive) {
            m_plcReplaySawStopped = !event.value(QStringLiteral("failed")).toBool();
            return; // A file reader never owns a scope connection to restore.
        }
        m_plcLiveSawStopped = true;
        m_plcLiveRestored = event.value(QStringLiteral("restored")).toBool();
        return; // Wait for process exit as well before taking back the port.
    }
    if (type == QStringLiteral("worker_diagnostic")) {
        m_plcLog->appendPlainText(tr("Decoder: %1").arg(event.value(QStringLiteral("message")).toString().left(16384)));
        return;
    }
    if (type == QStringLiteral("error") || type == QStringLiteral("warning")) {
        const QString message = event.value(QStringLiteral("message")).toString();
        m_plcLog->appendPlainText(tr("Live error: %1").arg(message));
        m_plcLiveStatus->setText(message);
        return;
    }
    if (type == QStringLiteral("status")) {
        const QString text = tr("%1 | Saved %2 | Header OK %3 | Beacons %4 | Queue %5 | Kept for later %6 | Messages %7")
            .arg(event.value(QStringLiteral("message")).toString()).arg(m_plcLiveCaptured)
            .arg(m_plcLiveHeaders).arg(m_plcLiveVerified).arg(event.value(QStringLiteral("queued")).toInt())
            .arg(event.value(QStringLiteral("deferred")).toInt()).arg(m_plcProtocolMessages);
        m_plcLiveStatus->setText(text);
        return;
    }
    if (type != QStringLiteral("capture") && type != QStringLiteral("beacon") && type != QStringLiteral("link") && type != QStringLiteral("decode_start")) return;
    const QString path = event.value(QStringLiteral("path")).toString();
    if (path.isEmpty()) return;
    int row = -1;
    for (int i = 0; i < m_plcLiveTable->rowCount(); ++i)
        if (m_plcLiveTable->item(i, 0)->data(Qt::UserRole + 1).toString() == path) { row = i; break; }
    if (row < 0) {
        // A decode-start notification is useful only for an existing capture.
        if (type == QStringLiteral("decode_start")) return;
        if (m_plcLiveTable->rowCount() >= 100) m_plcLiveTable->removeRow(0);
        row = m_plcLiveTable->rowCount();
        m_plcLiveTable->insertRow(row);
        for (int column = 0; column < 7; ++column) m_plcLiveTable->setItem(row, column, new QTableWidgetItem(QStringLiteral("-")));
    }
    auto *first = m_plcLiveTable->item(row, 0);
    QJsonObject details = QJsonDocument::fromJson(first->data(Qt::UserRole).toString().toUtf8()).object();
    const bool wasDecoded = details.contains(QStringLiteral("beacon")) || details.contains(QStringLiteral("link"));
    details.insert(type, event);
    first->setData(Qt::UserRole, QString::fromUtf8(QJsonDocument(details).toJson(QJsonDocument::Indented)));
    first->setData(Qt::UserRole + 1, path);
    first->setToolTip(path);
    QString timestamp = event.value(QStringLiteral("received_utc")).toString();
    if (timestamp.isEmpty() && first->text() == QStringLiteral("-")) timestamp = event.value(QStringLiteral("timestamp")).toString();
    if (!timestamp.isEmpty()) {
        const QDateTime parsed = QDateTime::fromString(timestamp, Qt::ISODateWithMs);
        first->setText(parsed.isValid() ? parsed.toLocalTime().toString(QStringLiteral("HH:mm:ss.zzz")) : timestamp);
        first->setToolTip(tr("PC receipt time: %1\n%2").arg(timestamp, path));
    }
    if (event.value(QStringLiteral("sequence")).isDouble())
        m_plcLiveTable->item(row, 1)->setText(QString::number(event.value(QStringLiteral("sequence")).toDouble(), 'f', 0));
    if (type == QStringLiteral("capture")) {
        m_plcLiveCaptured = event.value(QStringLiteral("captured")).toInt(m_plcLiveCaptured + 1);
        m_plcLiveTable->item(row, 2)->setText(event.value(QStringLiteral("queued")).toBool() ? tr("Queued") : tr("Saved for later"));
    } else if (type == QStringLiteral("decode_start")) {
        m_plcLiveTable->item(row, 2)->setText(tr("Decoding"));
    } else {
        const QJsonObject result = event.value(QStringLiteral("result")).toObject();
        const bool header = result.value(QStringLiteral("header_crc_ok")).toBool();
        const bool payload = result.value(QStringLiteral("payload_crc_ok")).toBool();
        const bool verified = header && payload && result.value(QStringLiteral("payload_decoded")).toBool() &&
            result.value(QStringLiteral("status")).toString() == QStringLiteral("valid_beacon") && result.value(QStringLiteral("beacon")).isObject();
        if (!wasDecoded) { m_plcLiveHeaders += header; m_plcLiveVerified += verified; }
        m_plcLiveTable->item(row, 2)->setText(verified ? tr("VERIFIED Beacon") : result.value(QStringLiteral("status")).toString(tr("Invalid result")));
        m_plcLiveTable->item(row, 3)->setText(header ? tr("OK") : tr("Not valid"));
        m_plcLiveTable->item(row, 4)->setText(payload ? tr("OK") : tr("Not valid"));
        const QJsonObject beacon = result.value(QStringLiteral("beacon")).toObject();
        m_plcLiveTable->item(row, 5)->setText(verified ? beacon.value(QStringLiteral("network_id_hex")).toString() : QStringLiteral("-"));
        m_plcLiveTable->item(row, 6)->setText(verified && beacon.value(QStringLiteral("source_tei")).isDouble()
            ? QString::number(beacon.value(QStringLiteral("source_tei")).toInt()) : QStringLiteral("-"));
        for (int column = 2; column < 7; ++column)
            m_plcLiveTable->item(row, column)->setForeground(verified ? QColor(QStringLiteral("#16a34a")) : palette().color(QPalette::Text));
    }
    if (m_plcLiveTable->currentRow() == row) m_plcLiveDetails->setPlainText(first->data(Qt::UserRole).toString());
    // Do not move the selection or scroll position: a user reading a row keeps it still.
}

void MainWindow::handlePlcProtocolEvent(const QJsonObject &event)
{
    if (!event.value(QStringLiteral("message")).isObject()) return;
    const QJsonObject message = event.value(QStringLiteral("message")).toObject();
    const QString protocol = message.value(QStringLiteral("protocol")).toString().trimmed();
    const QString name = message.value(QStringLiteral("name")).toString().trimmed();
    if (protocol.isEmpty() || name.isEmpty()) return;
    const auto eventId = event.value(QStringLiteral("event_id"));
    const QString id = eventId.isDouble() ? QString::number(eventId.toDouble(), 'g', 17) : eventId.toString();
    int row = -1;
    if (!id.isEmpty()) {
        for (int i = 0; i < m_plcProtocolTable->rowCount(); ++i)
            if (m_plcProtocolTable->item(i, 0)->data(Qt::UserRole + 1).toString() == id) { row = i; break; }
    }
    if (row < 0) {
        if (m_plcProtocolTable->rowCount() >= 100) {
            const bool evictsSelection = m_plcProtocolTable->currentRow() == 0;
            m_plcProtocolTable->removeRow(0);
            if (evictsSelection) {
                m_plcProtocolTable->setCurrentCell(-1, -1);
                m_plcProtocolTable->clearSelection();
                m_plcProtocolDetails->setPlainText(tr("The selected message left the latest 100 rows. It remains in the saved session log."));
            }
        }
        row = m_plcProtocolTable->rowCount();
        m_plcProtocolTable->insertRow(row);
        for (int c = 0; c < 6; ++c) m_plcProtocolTable->setItem(row, c, new QTableWidgetItem);
        ++m_plcProtocolMessages;
    }
    auto *first = m_plcProtocolTable->item(row, 0);
    QString details = QString::fromUtf8(QJsonDocument(event).toJson(QJsonDocument::Indented));
    if (details.size() > 128 * 1024)
        details = details.left(128 * 1024) + tr("\n[Display truncated at 128 Ki characters; complete data remains in the saved session log.]");
    first->setData(Qt::UserRole, details);
    first->setData(Qt::UserRole + 1, id);
    QString timestamp = event.value(QStringLiteral("received_utc")).toString();
    if (timestamp.isEmpty()) timestamp = message.value(QStringLiteral("timestamp")).toString();
    QDateTime parsed = QDateTime::fromString(timestamp, Qt::ISODateWithMs);
    if (!parsed.isValid() && message.value(QStringLiteral("timestamp")).isDouble()) {
        const double seconds = message.value(QStringLiteral("timestamp")).toDouble();
        if (std::isfinite(seconds) && std::abs(seconds) < 8640000000000.0)
            parsed = QDateTime::fromMSecsSinceEpoch(qint64(seconds * 1000)).toUTC();
    }
    // The envelope's timestamp is when replay emitted the event. Never silently
    // replace a present but invalid original packet timestamp with that value.
    if (!parsed.isValid() && timestamp.isEmpty() && !message.contains(QStringLiteral("timestamp"))) {
        timestamp = event.value(QStringLiteral("timestamp")).toString();
        parsed = QDateTime::fromString(timestamp, Qt::ISODateWithMs);
    }
    first->setText(parsed.isValid() ? parsed.toLocalTime().toString(QStringLiteral("HH:mm:ss.zzz")) : tr("Time unavailable"));
    first->setToolTip(parsed.isValid() ? parsed.toString(Qt::ISODateWithMs) : timestamp.left(256));
    const QString source = message.value(QStringLiteral("source")).toString();
    const QString destination = message.value(QStringLiteral("destination")).toString();
    QString direction = message.value(QStringLiteral("direction")).toString();
    if (direction.isEmpty() && (!source.isEmpty() || !destination.isEmpty()))
        direction = source + QStringLiteral(" → ") + destination;
    const QString rawStatus = message.value(QStringLiteral("status")).toString();
    QString status;
    QColor color = palette().color(QPalette::Text);
    if (rawStatus == QStringLiteral("decoded")) {
        status = tr("Decoded");
    } else if (rawStatus == QStringLiteral("encrypted")) {
        status = tr("Encrypted"); color = QColor(QStringLiteral("#d97706"));
    } else if (rawStatus == QStringLiteral("partial") || rawStatus == QStringLiteral("incomplete")) {
        status = tr("Incomplete"); color = QColor(QStringLiteral("#d97706"));
    } else if (rawStatus == QStringLiteral("unsupported")) {
        status = tr("Unsupported"); color = QColor(QStringLiteral("#d97706"));
    } else if (rawStatus == QStringLiteral("header_only")) {
        status = tr("Header only"); color = QColor(QStringLiteral("#d97706"));
    } else if (rawStatus == QStringLiteral("invalid") || rawStatus == QStringLiteral("error")) {
        status = tr("Invalid"); color = QColor(QStringLiteral("#dc2626"));
    } else {
        status = tr("Unconfirmed");
    }
    const QString values[] = {protocol, name, direction, status, message.value(QStringLiteral("summary")).toString()};
    for (int c = 1; c < 6; ++c) {
        auto *item = m_plcProtocolTable->item(row, c);
        item->setText(values[c - 1].left(c == 5 ? 320 : 160));
        item->setToolTip(values[c - 1].left(2048));
        item->setForeground(c == 4 ? color : palette().color(QPalette::Text));
    }
    m_plcProtocolTable->item(row, 3)->setToolTip(tr("Source: %1\nDestination: %2").arg(source.left(512), destination.left(512)));
    if (event.value(QStringLiteral("demo")).toBool()) m_plcProtocolDemo = true;
    m_plcProtocolCount->setText((m_plcProtocolDemo ? tr("SYNTHETIC DEMO — ") : QString()) +
        tr("%1 protocol messages; showing latest %2. Select a row for fields and reception details.")
        .arg(m_plcProtocolMessages).arg(m_plcProtocolTable->rowCount()));
    if (m_plcProtocolTable->currentRow() == row) m_plcProtocolDetails->setPlainText(details);
}

void MainWindow::updatePlcStatus()
{
    if (!m_plcStatus) return;
    m_plcStatus->setText(tr("Saved: %1 | Queued: %2/8 | Decoder: %3 | Saved for later: %4")
        .arg(m_plcSaved).arg(m_plcPending.size())
        .arg(m_plcCapturePath.isEmpty() ? tr("idle") : tr("working")).arg(m_plcDeferred));
}

QStringList MainWindow::plcDecodeArguments(const PlcCapture &capture, const QString &appDir)
{
    const QString script = QDir(appDir).filePath(QStringLiteral("plc_poc/") + capture.decoderScript);
    const QString decoder = QDir(appDir).filePath(QStringLiteral("plc_poc/hpgp-emis-rx"));
    return {script, QStringLiteral("--input"), capture.path,
            QStringLiteral("--sample-rate"), QString::number(capture.sampleRate, 'g', 12),
            QStringLiteral("--channel"), QString::number(capture.channel + 1),
            QStringLiteral("--highpass-hz"), QString::number(capture.highpassHz),
            QStringLiteral("--decoder-dir"), decoder,
            QStringLiteral("--json-output"), capture.path + QStringLiteral(".decode.json")};
}

QString MainWindow::plcOutcomeText(const QJsonObject &result)
{
    const QString status = result.value(QStringLiteral("status")).toString(QStringLiteral("unknown"));
    if (status == QStringLiteral("valid_beacon") && result.value(QStringLiteral("header_crc_ok")).toBool() &&
        result.value(QStringLiteral("payload_crc_ok")).toBool() && result.value(QStringLiteral("payload_decoded")).toBool() &&
        result.value(QStringLiteral("beacon")).isObject()) {
        const QJsonObject beacon = result.value(QStringLiteral("beacon")).toObject();
        return tr("BEACON VERIFIED: header CRC24 OK, payload CRC32 OK\nNID: %1 | Source TEI: %2 | Management entries: %3")
            .arg(beacon.value(QStringLiteral("network_id_hex")).toString())
            .arg(beacon.value(QStringLiteral("source_tei")).toInt())
            .arg(beacon.value(QStringLiteral("management_entry_count")).toInt());
    }
    if (result.value(QStringLiteral("header_crc_ok")).toBool())
        return tr("Header CRC24 OK; payload not validated (%1)").arg(status);
    return tr("No valid header (%1)").arg(status);
}

void MainWindow::startNextPlcDecode()
{
    if (m_plcProcess->state() != QProcess::NotRunning || !m_plcCapturePath.isEmpty() || m_plcPending.isEmpty()) return;
    const PlcCapture capture = m_plcPending.takeFirst();
    const QString appDir = QCoreApplication::applicationDirPath();
    const QStringList arguments = plcDecodeArguments(capture, appDir);
    const QString script = arguments.first();
    const QString decoder = QDir(appDir).filePath(QStringLiteral("plc_poc/hpgp-emis-rx"));
    if (!QFileInfo::exists(script) || !QFileInfo::exists(decoder)) {
        m_plcDeferred += 1 + m_plcPending.size();
        m_plcPending.clear();
        m_plcLog->appendPlainText(tr("Decoder files missing beside zoyi_gui.exe (plc_poc). All captures kept for later."));
        updatePlcStatus();
        return;
    }
    m_plcCapturePath = capture.path;
    m_plcBeaconRunning = capture.decoderScript == QStringLiteral("decode_beacon.py");
    m_plcDecoderOutput.clear();
    m_plcLog->appendPlainText(m_plcBeaconRunning ? tr("Decoding complete Beacon (CRC24 + CRC32 required)")
                                              : tr("Decoding PHY header only"));
    m_plcProcess->setProgram(QStringLiteral("python"));
    m_plcProcess->setArguments(arguments);
    m_plcDeadline->start(45000);
    m_plcProcess->start();
    updatePlcStatus();
}

void MainWindow::handlePlcRecord(const WaveFrame &rec)
{
    if (m_plcLiveActive || m_netActive || !m_plcNext || (!m_plcNext->isChecked() && !m_plcContinuous->isChecked()) || rec.running || !rec.full)
        return;
    const int channel = m_plcChannel->currentData().toInt();
    if (rec.seq < 0 || rec.seq == m_plcLastSequence[channel]) return;
    const ChannelFrame &ch = rec.ch[channel];
    if (!ch.valid || ch.v.isEmpty() || ch.isPeak() || ch.stride != 1 || ch.xinc <= 0.0 ||
        !std::isfinite(ch.xinc) || ch.v.size() != rec.recN) {
        m_plcLog->appendPlainText(tr("Capture skipped: CH%1 is not a complete raw record. Check the stopped scope and channel.").arg(channel + 1));
        m_plcNext->setChecked(false);
        return;
    }
    const QString captureDir = plcCaptureDirectory();
    if (!QDir().mkpath(captureDir)) {
        m_plcLog->appendPlainText(tr("Could not create capture folder: %1").arg(captureDir));
        m_plcNext->setChecked(false);
        return;
    }
    const QDateTime received = QDateTime::currentDateTimeUtc();
    const QString capture = QDir(captureDir).filePath(
        QStringLiteral("scope_%1_ch%2_seq%3_%4.f32").arg(received.toString(QStringLiteral("yyyyMMdd_HHmmss_zzz")))
            .arg(channel + 1).arg(rec.seq).arg(QUuid::createUuid().toString(QUuid::WithoutBraces).left(8)));
    QSaveFile file(capture);
    if (!file.open(QIODevice::WriteOnly)) {
        m_plcLog->appendPlainText(tr("Could not write capture: %1").arg(capture));
        m_plcNext->setChecked(false);
        return;
    }
    QDataStream stream(&file);
    stream.setByteOrder(QDataStream::LittleEndian);
    stream.setFloatingPointPrecision(QDataStream::SinglePrecision);
    for (float v : ch.v) stream << v;
    if (stream.status() != QDataStream::Ok || !file.commit()) {
        m_plcLog->appendPlainText(tr("Could not save all capture samples: %1").arg(capture));
        m_plcNext->setChecked(false);
        return;
    }
    m_plcLastSequence[channel] = rec.seq;
    m_plcNext->setChecked(false);
    ++m_plcSaved;
    const double sampleRate = 1.0 / ch.xinc;
    const int highpassHz = m_plcHighpass->isChecked() ? 1800000 : 0;
    const QString decoderScript = m_plcBeacon->isChecked() ? QStringLiteral("decode_beacon.py") : QStringLiteral("decode_capture.py");
    const QJsonObject metadata{
        {QStringLiteral("schema"), QStringLiteral("zoyi-plc-capture-v1")},
        {QStringLiteral("source"), QStringLiteral("zoyi_gui")},
        {QStringLiteral("device_idn"), m_idn},
        {QStringLiteral("sequence"), rec.seq},
        {QStringLiteral("received_utc"), received.toString(Qt::ISODateWithMs)},
        {QStringLiteral("timestamp_kind"), QStringLiteral("PC receipt time, not RF arrival time")},
        {QStringLiteral("channel"), channel + 1},
        {QStringLiteral("format"), QStringLiteral("little-endian float32 volts")},
        {QStringLiteral("samples"), int(ch.v.size())},
        {QStringLiteral("sample_rate_hz"), sampleRate},
        {QStringLiteral("duration_s"), ch.v.size() * ch.xinc},
        {QStringLiteral("full_raw"), true},
        {QStringLiteral("stored_signal"), QStringLiteral("unfiltered calibrated volts")},
        {QStringLiteral("decoder_highpass_hz"), highpassHz},
        {QStringLiteral("decoder_script"), decoderScript},
        {QStringLiteral("stride"), ch.stride},
        {QStringLiteral("xorigin_s"), ch.xorig},
        {QStringLiteral("yinc_v"), ch.yinc},
        {QStringLiteral("yorg"), ch.yorg},
        {QStringLiteral("yref"), ch.yref},
        {QStringLiteral("timebase_s_per_div"), rec.scal},
        {QStringLiteral("trigger_position_percent"), rec.pos},
        {QStringLiteral("coupling_note"), QStringLiteral("Use suitable CP/PLC coupling; AC alone does not remove CP PWM")}
    };
    QSaveFile metaFile(capture + QStringLiteral(".json"));
    const QByteArray metaBytes = QJsonDocument(metadata).toJson();
    if (!metaFile.open(QIODevice::WriteOnly) || metaFile.write(metaBytes) != metaBytes.size() || !metaFile.commit())
        m_plcLog->appendPlainText(tr("Warning: metadata could not be saved for %1").arg(capture));
    m_plcLog->appendPlainText(tr("Saved CH%1 seq %2: %3 points at %4 MSa/s (%5 ms): %6")
        .arg(channel + 1).arg(rec.seq).arg(ch.v.size()).arg(sampleRate / 1e6, 0, 'f', 2)
        .arg(ch.v.size() * ch.xinc * 1e3, 0, 'f', 3).arg(capture));
    if (m_plcPending.size() >= 8) {
        ++m_plcDeferred;
        m_plcLog->appendPlainText(tr("Decoder queue full. Capture saved for later processing."));
    } else {
        m_plcPending.append({capture, sampleRate, channel, highpassHz, decoderScript});
        startNextPlcDecode();
    }
    updatePlcStatus();
}

void MainWindow::showDeviceInfo()
{
    static const char *const names[] = {"Identity (*IDN?)",
                                        "Performance (SYST:PERF?)",
                                        "Memory (SYST:MEM?)",
                                        "Boot timing (SYST:BOOT?)",
                                        "Stalls (SYST:STAL?)",
                                        "Core clock MHz (SYST:CLOC:MODE?)",
                                        "SCPI version (SYST:VERS?)"};
    static const char *const cmds[] = {"*IDN?",      "SYST:PERF?",      "SYST:MEM?", "SYST:BOOT?",
                                       "SYST:STAL?", "SYST:CLOC:MODE?", "SYST:VERS?"};
    constexpr int n = int(sizeof cmds / sizeof *cmds);
    if (!m_info) {
        m_info = new QDialog(this);
        m_info->setWindowTitle(tr("Device"));
        auto *form = new QFormLayout(m_info);
        for (int i = 0; i < n; ++i) {
            auto *v = new QLabel(QStringLiteral("--"), m_info);
            v->setTextInteractionFlags(Qt::TextSelectableByMouse);
            v->setFont(theme::monoFont());
            v->setWordWrap(true);
            v->setMinimumWidth(420);
            form->addRow(tr(names[i]), v);
            m_infoVals << v;
        }
        auto *app = new QLabel(QLatin1String(ZOYI_GUI_VERSION), m_info);
        app->setFont(theme::monoFont());
        app->setTextInteractionFlags(Qt::TextSelectableByMouse);
        form->addRow(tr("zoyi_gui version"), app);
        auto *again = new QPushButton(tr("Refresh"), m_info);
        connect(again, &QPushButton::clicked, this, &MainWindow::showDeviceInfo);
        form->addRow(QString(), again);
        auto *note = new QLabel(tr("Fields: PERF = uptime ms, core Hz, captures, projections, "
                                   "flushes, cycles. MEM = valid, total, used, peak, free, "
                                   "largest free, fragmentation %. Backlight, power and file "
                                   "settings have no SCPI command yet."),
                                m_info);
        note->setWordWrap(true);
        note->setProperty("cls", QStringLiteral("dim"));
        form->addRow(note);
    }
    for (QLabel *l : m_infoVals)
        l->setText(QStringLiteral("..."));
    if (m_online)
        for (int i = 0; i < n; ++i)
            emit wantRequest(60 + i, QString::fromLatin1(cmds[i]), false);
    m_info->show();
    m_info->raise();
}

void MainWindow::saveScreenshot(const QByteArray &bmp)
{
    QImage img = QImage::fromData(bmp, "BMP");
    if (img.isNull()) {
        statusBar()->showMessage(tr("Screenshot failed: no image from the meter"), 8000);
        return;
    }
    QGuiApplication::clipboard()->setImage(img);
    const QString dir = QStandardPaths::writableLocation(QStandardPaths::PicturesLocation);
    const QString def = QDir(dir).filePath(
        QStringLiteral("zoyi_%1.png")
            .arg(QDateTime::currentDateTime().toString(QStringLiteral("yyyyMMdd_HHmmss"))));
    const QString path = QFileDialog::getSaveFileName(this, tr("Save meter screenshot"), def,
                                                      tr("PNG image (*.png)"));
    if (path.isEmpty()) {
        statusBar()->showMessage(tr("Screenshot copied to the clipboard"), 5000);
        return;
    }
    if (img.save(path, "PNG"))
        statusBar()->showMessage(tr("Screenshot saved and copied: %1").arg(path), 8000);
    else
        statusBar()->showMessage(tr("Could not save %1").arg(path), 8000);
}

void MainWindow::onTraffic(const QString &line)
{
    QString color = QStringLiteral("#94a3b8"); // "->" sent
    if (line.startsWith(QLatin1String("<-")))
        color = QStringLiteral("#e2e8f0");
    else if (line.startsWith(QLatin1Char('!')))
        color = QStringLiteral("#f87171");
    else if (line.startsWith(QLatin1Char('.')))
        color = QStringLiteral("#64748b");
    m_console->appendHtml(QStringLiteral("<span style=\"color:%1\">[%2] %3</span>")
                              .arg(color,
                                   QTime::currentTime().toString(QStringLiteral("HH:mm:ss.zzz")),
                                   line.toHtmlEscaped()));
    if (m_verbose)
        std::fprintf(stderr, "%s\n", line.toLocal8Bit().constData());
}

void MainWindow::onResponse(qint64 cookie, const QString &cmd, const QString &answer)
{
    Q_UNUSED(cookie);
    if (cmd == QLatin1String("*IDN?")) {
        m_idn = answer.trimmed();
        // IDN: vendor,model,serial,version -> "COM28 - vendor version"
        const QStringList parts = answer.split(QLatin1Char(','));
        if (parts.size() >= 4 && !m_port.isEmpty())
            setLinkChip(QStringLiteral("#4ade80"),
                        QStringLiteral("%1 - %2 %3")
                            .arg(m_port, parts.at(0).trimmed(), parts.at(3).trimmed()));
        updateAnalysis(); // the guide's model, when SYST:CAP? is not served
    }
}

void MainWindow::onScpiError(const QString &err)
{
    Q_UNUSED(err); // already visible in the console as "! SYST:ERR ..."
}

void MainWindow::sendManual()
{
    if (m_plcLiveActive || (m_netActive && m_netSerial)) return;
    const QString cmd = m_input->text().trimmed();
    if (cmd.isEmpty())
        return;
    m_input->clear();
    if (cmd.endsWith(QLatin1Char('?')))
        emit wantQuery(cmd, ++m_cookie);
    else
        emit wantCommand(cmd, ++m_cookie);
}

void MainWindow::setChipState(const QString &cls, const QString &text)
{
    m_chip->setText(text);
    m_chip->setProperty("cls", cls);
    repolish(m_chip);
}

void MainWindow::setLinkChip(const QString &ledColor, const QString &text)
{
    m_link->setText(QStringLiteral("<span style=\"color:%1\">&#9679;</span>  %2")
                        .arg(ledColor, text.toHtmlEscaped()));
}
