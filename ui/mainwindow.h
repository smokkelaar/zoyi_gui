#pragma once

#include <QElapsedTimer>
#include <QMainWindow>
#include <QStringList>

#include "core/mcpserver.h"

class QComboBox;
class QPushButton;
class QPlainTextEdit;
class QLineEdit;
class QLabel;
class QJsonObject;
class QThread;
class QTimer;
class ScpiClient;
class FramePump;
class WaveView;
class ControlDock;
class HorizBar;
struct DeviceCaps;
struct WaveFrame;

// Main window: link toolbar (port picker, connect, status chip, IDN),
// central waveform view (frame pump + plot), and a bottom SCPI console
// dock that echoes client traffic and sends manual commands.
class MainWindow : public QMainWindow, public McpHost {
    Q_OBJECT
public:
    explicit MainWindow(const QString &autoPort = QString(),
                        bool verbose = false,
                        int mcpPort = 0, // > 0: start the MCP server on it
                        QWidget *parent = nullptr);
    ~MainWindow() override;

signals:
    void wantOpen(const QString &port);
    void wantClose();
    void wantLeave(const QString &cmd); // ScpiClient::leaveThenClose
    void wantModeSwitch(const QString &cmd); // ScpiClient::commandThenClose
    void wantCommand(const QString &cmd, qint64 cookie);
    void wantQuery(const QString &cmd, qint64 cookie);
    void wantRunStop(bool run);
    void wantArm();
    void wantRequest(int tag, const QString &cmd, bool raw); // FramePump::request
    void wantLatestRequest(int tag, const QString &cmd, bool raw, const QString &key); // ... requestLatest
    void wantSet(const QString &cmd);                       // FramePump::sendCommand
    void wantPumpStart(); // 5: the scope pump runs only in SCOP mode
    void wantPumpStop();  // the meter left SCOP mode on the same link
    void wantVoltageOptimization(int channel, double minimumV, double maximumV);

protected:
    void closeEvent(QCloseEvent *event) override; // QSettings

private slots:
    void onPumpReply(int tag, const QString &text, const QByteArray &raw);
    void onAcqStatus(const QString &stat); // TRIG:STAT? -> chip + Run button
    void refreshPorts();
    void autoConnect(); // the last port when it is back, else the only ZOYI meter
    void toggleConnect();
    void onOpened(const QString &port);
    void onClosed();
    void onFailed(const QString &what);
    void onTraffic(const QString &line);
    void onResponse(qint64 cookie, const QString &cmd, const QString &answer);
    void onScpiError(const QString &err);
    void sendManual();
    void onCaps(const DeviceCaps &caps); // SYST:CAP?: Analysis dock

public:
    Status mcpStatus() const override;
    bool mcpSwitchMode(const QString &mode, QString *why) override;
    bool mcpMeasurements(int ch, meas::Result &out, QString *why) const override;

private:
    void switchMode(const QString &want); // SCOP, DMM or GEN
    void setMcp(bool on, quint16 port);
    void setChipState(const QString &cls, const QString &text);
    void setLinkChip(const QString &ledColor, const QString &text);
    void requestVoltageOptimization(int channel);
    void checkVoltageOptimizationFrame(const WaveFrame &frame);
    void updateVoltageView();
    void cancelVoltageOptimizations();
    struct VoltageOptimization {
        bool pending = false, confirmed = false, single = false;
        int previousSequence = -1;
        double scale = 0.0, offset = 0.0;
        QTimer *deadline = nullptr;
    };
    VoltageOptimization m_voltageOptimization[2];

    QComboBox *m_ports = nullptr;
    QPushButton *m_connect = nullptr;
    QPushButton *m_refresh = nullptr;
    QPushButton *m_run = nullptr;    // Run / Stopped toggle (RUN / STOP)
    QPushButton *m_arm = nullptr;    // SING
    QPushButton *m_center = nullptr; // TIM:OFFS 0
    bool m_acqRunning = true;        // last TRIG:STAT? != STOP
    // Force, Autoscale, Screenshot, Remote, auto reconnect.
    QPushButton *m_force = nullptr;
    QPushButton *m_autoscale = nullptr;
    QPushButton *m_more = nullptr;
    class QAction *m_shotAct = nullptr;
    class QAction *m_remoteAct = nullptr;
    class QMenu *m_saveMenu = nullptr;
    class QAction *m_deviceAct = nullptr;
    class QAction *m_calAct = nullptr;
    class CalWizard *m_cal = nullptr; // scope calibration guide
    bool m_calWaited = false;         // quit waited once for its restore
    QString m_capsModel;               // SYST:CAP? MODEL= of this link
    class QAction *m_autoReAct = nullptr;
    class QAction *m_parAct = nullptr; // SYST:PAR ON: mode changes keep the link (OpenOSC 0.22.10+)
    class QAction *m_allPortsAct = nullptr; // list every serial port, not only ZOYI meters
    bool m_parallel = false;  // SYST:PAR? answered 1 on this link
    bool m_parTried = false;  // SYST:PAR ON sent on this link
    bool m_parOurs = false;   // ours (kept over auto-reconnects): only then does Disconnect turn it off
    int m_parZeros = 0;       // 0 replies since our ON (the first may predate it)
    int m_parTick = 0;        // poll ticks: SYST:PAR? re-read every 5th while following
    bool m_parKnown = false;  // SYST:PAR? answered (0, 1 or not served) on this link
    int m_parAsks = 0;        // SYST:PAR? sent on this link (retried by the 2 s poll)
    bool leaveParallel();     // SYST:PAR OFF then close, if this app may have turned it on
    bool m_quitting = false;  // window close waits for leaveParallel's close
    bool m_leaving = false;   // SYST:PAR OFF queued, port not closed yet
    bool m_forceQuit = false; // quit's 4 s fallback ran out
    void updateModeTip();
    QString m_modeWant;       // a parallel-mode switch on its way: the poll leaves the box alone
    QElapsedTimer m_modeWantClock;
    QTimer *m_reTimer = nullptr;
    bool m_userClose = false;  // Disconnect pressed: no auto reconnect
    QString m_lastPort;        // port of the last good link
    void saveScreenshot(const QByteArray &bmp);
    void handlePlcRecord(const WaveFrame &rec);
    void showPlcPanel();
    void buildNetPanel();
    void showNetPanel();
    void startNet(bool synthetic);
    void beginNet(const QString &program, const QStringList &arguments, const QString &port, bool synthetic, const QString &output);
    void stopNet();
    void finishNet(bool restored);
    void updateNetControls();
    class NetScannerPanel *m_net = nullptr;
    class QDockWidget *m_netDock = nullptr;
    bool m_netActive = false, m_netSerial = false, m_netWaiting = false, m_netCloseAfter = false, m_netReconnect = false;
    QString m_netPort, m_netProgram, m_netWorkingDirectory;
    QStringList m_netArguments;
    void startNextPlcDecode();
    void updatePlcStatus();
    QString plcCaptureDirectory() const;
    // CSV save of the shown frame (whole = false) or the whole record.
    void saveCsv(bool whole);
    // Device info dialog (IDN, PERF, MEM, BOOT, STAL, clock).
    void showDeviceInfo();
    class QDialog *m_info = nullptr;
    class QDockWidget *m_plcDock = nullptr;
    QComboBox *m_plcChannel = nullptr;
    class QCheckBox *m_plcHighpass = nullptr;
    class QCheckBox *m_plcBeacon = nullptr;
    class QCheckBox *m_plcNext = nullptr;
    class QCheckBox *m_plcContinuous = nullptr;
    QLabel *m_plcStatus = nullptr;
    QTimer *m_plcDeadline = nullptr;
    class QPlainTextEdit *m_plcLog = nullptr;
    class QProcess *m_plcProcess = nullptr;
    QString m_plcCapturePath;
    QByteArray m_plcDecoderOutput;
    bool m_plcBeaconRunning = false;
    struct PlcCapture { QString path; double sampleRate; int channel; int highpassHz; QString decoderScript; };
    static QStringList plcDecodeArguments(const PlcCapture &capture, const QString &appDir);
    static QString plcOutcomeText(const QJsonObject &result);
    void startPlcLive();
    void beginPlcLive(const QString &program, const QStringList &arguments, const QString &port);
    void stopPlcLive();
    void finishPlcLive(bool safeToReconnect);
    void readPlcLive(const QByteArray &bytes);
    void handlePlcLiveEvent(const QJsonObject &event);
    void handlePlcProtocolEvent(const QJsonObject &event);
    void startPlcReplay();
    void startPlcReplayFile(const QString &input, bool demo = false);
    void beginPlcReplay(const QString &program, const QStringList &arguments);
    void stopPlcReplay();
    void finishPlcReplay(bool completed);
    void updatePlcLiveControls();
    static QStringList plcLiveArguments(const QString &appDir, const QString &port, int channel, const QString &output);
    static QStringList plcReplayArguments(const QString &appDir, const QString &input, const QString &output);
    QPushButton *m_plcLiveStart = nullptr;
    QPushButton *m_plcLiveStop = nullptr;
    QPushButton *m_plcReplay = nullptr;
    QPushButton *m_plcDemo = nullptr;
    QLabel *m_plcLiveStatus = nullptr;
    class QTabWidget *m_plcTabs = nullptr;
    class QTableWidget *m_plcLiveTable = nullptr;
    QPlainTextEdit *m_plcLiveDetails = nullptr;
    QTableWidget *m_plcProtocolTable = nullptr;
    QPlainTextEdit *m_plcProtocolDetails = nullptr;
    QLabel *m_plcProtocolCount = nullptr;
    class QProcess *m_plcLiveProcess = nullptr;
    QProcess *m_plcReplayProcess = nullptr;
    QTimer *m_plcLiveStopNotice = nullptr;
    QByteArray m_plcLiveBuffer;
    QString m_plcLivePort;
    QString m_plcLiveOutput;
    bool m_plcLiveActive = false;
    bool m_plcLiveWaitingForClose = false;
    bool m_plcLiveStopping = false;
    bool m_plcLiveRestored = false;
    bool m_plcLiveSawStopped = false;
    bool m_plcLiveDropLine = false;
    bool m_plcLiveCloseAfter = false;
    bool m_plcLiveReconnect = false;
    bool m_plcReplayActive = false;
    bool m_plcReplayStopping = false;
    bool m_plcReplayCloseAfter = false;
    bool m_plcReplaySawStopped = false;
    bool m_plcProtocolDemo = false;
    unsigned m_plcReplayGeneration = 0;
    int m_plcProtocolMessages = 0;
    int m_plcLiveCaptured = 0;
    int m_plcLiveVerified = 0;
    int m_plcLiveHeaders = 0;
    QList<PlcCapture> m_plcPending;
    int m_plcLastSequence[2] = {-1, -1};
    int m_plcSaved = 0;
    int m_plcDeferred = 0;
    QList<QLabel *> m_infoVals;
    // 5/6: meter mode (SYST:MODE?) picks the page: scope, DMM or generator.
    void setMeterMode(const QString &mode);
    class QStackedWidget *m_stack = nullptr;
    class DmmPanel *m_dmm = nullptr;
    class GenPanel *m_gen = nullptr;
    class AnalysisPanel *m_analysis = nullptr; // FFT and Bode (right dock)
    class QDockWidget *m_analysisDock = nullptr;
    class QAction *m_analysisAct = nullptr;
    bool m_analysisShown = false; // its dock on screen (not tabbed away)
    class MenuPanel *m_menus = nullptr; // the meter's menus over SCPI (right dock)
    class QDockWidget *m_menusDock = nullptr;
    class QAction *m_menusAct = nullptr;
    bool m_menusShown = false;
    void updateMenus();
    QString m_capsShown;          // model + firmware announced this link
    void updateAnalysis(); // poll only online, in scope mode, dock shown
    QComboBox *m_mode = nullptr;
    QString m_meterMode;  // "SCOP" / "DMM" / "GEN", empty = not known yet
    QTimer *m_modeTimer = nullptr; // 2.5 s SYST:MODE? fallback
    QTimer *m_capTimer = nullptr;  // SYST:CAP? retry until it answers
    QTimer *m_modePoll = nullptr;  // SYST:MODE? every 2 s: a change on the meter keeps the link
    int m_capTries = 0;
    bool m_modeSwitching = false;  // SYST:MODE sent, link not yet closed: the poll leaves the box alone
    bool m_clean = false;          // Clean view active
    QByteArray m_normalState;      // dock layout saved before Clean/DMM/GEN hide
    class QDockWidget *m_leftDock = nullptr;
    QLabel *m_chip = nullptr;
    QLabel *m_link = nullptr;
    // Status bar: trigger state, acquisition, core clock.
    QLabel *m_statLed = nullptr;
    QLabel *m_statTrig = nullptr;
    QLabel *m_statAcq = nullptr;
    QLabel *m_statCore = nullptr;
    void setStatusTele(double srat, int mdep, double coreHz, int known);
    void applySwap(bool on); // the meter's Swap CH1/CH2 (DISP:SWAP?)
    QPlainTextEdit *m_console = nullptr;
    QLineEdit *m_input = nullptr;
    WaveView *m_view = nullptr;
    ControlDock *m_controls = nullptr;
    HorizBar *m_horiz = nullptr;
    class MeasBar *m_meas = nullptr;
    ScpiClient *m_client = nullptr;
    FramePump *m_pump = nullptr;
    QThread *m_thread = nullptr;
    bool m_verbose = false;
    bool m_online = false;
    QString m_port;
    QString m_idn; // *IDN? of this link
    QString m_autoTried; // autoConnect opened it once and it is still listed: not again
    QString m_cliPort; // named on the command line: listed and opened even if not a ZOYI port
    McpServer *m_mcp = nullptr;
    class QAction *m_mcpAct = nullptr;
    qint64 m_cookie = 0;
};
