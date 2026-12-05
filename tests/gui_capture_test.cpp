#include <QApplication>
#include <QCheckBox>
#include <QComboBox>
#include <QDataStream>
#include <QDir>
#include <QFile>
#include <QJsonDocument>
#include <QJsonObject>
#include <QSettings>
#include <QTemporaryDir>
#include <QTimer>
#include <QElapsedTimer>
#include <QProcess>
#include <QTableWidget>
#include <QPushButton>
#include <QLabel>
#include <QThread>
#include <QDockWidget>
#include <QScreen>
#include <QtPlugin>
#include "core/framepump.h"
#include "core/mcpserver.h"
#include "core/scpiclient.h"
#define private public
#include "ui/mainwindow.h"
#undef private
#include <cstdio>
#include <cstdlib>
Q_IMPORT_PLUGIN(QWindowsIntegrationPlugin)
static void check(bool value, const char *what) {
    if (!value) { std::fprintf(stderr, "FAIL: %s\n", what); std::exit(1); }
}
template<typename Predicate> static bool until(Predicate predicate, int timeout = 5000) {
    QElapsedTimer elapsed; elapsed.start();
    while (!predicate() && elapsed.elapsed() < timeout) {
        QCoreApplication::processEvents(QEventLoop::AllEvents, 20);
        QThread::msleep(2);
    }
    return predicate();
}
int main(int argc, char **argv) {
    QApplication app(argc, argv);
    QTemporaryDir settings;
    QCoreApplication::setOrganizationName("ZoyiTest");
    QCoreApplication::setApplicationName("PlcCaptureTest");
    QSettings::setDefaultFormat(QSettings::IniFormat);
    QSettings::setPath(QSettings::IniFormat, QSettings::UserScope, settings.path());
    MainWindow window;
    window.m_userClose = true;
    window.m_reTimer->stop();
    QObject::disconnect(&window, nullptr, window.m_client, nullptr);
    // Exercise real dock layout without mapping a window on the user's screen.
    window.setAttribute(Qt::WA_DontShowOnScreen);
    window.m_plcDock->setAttribute(Qt::WA_DontShowOnScreen);
    window.resize(1300, 900);
    window.show();
    window.m_plcDock->resize(240, 300);
    window.showPlcPanel();
    check(until([&] { return window.m_plcDock->isFloating(); }), "cramped PLC panel opens in a readable floating window");
    check(window.m_plcDock->screen()->availableGeometry().contains(window.m_plcDock->frameGeometry()), "floating PLC panel fits available screen");
    const QRect readableGeometry = window.m_plcDock->geometry();
    window.showPlcPanel();
    QCoreApplication::processEvents();
    check(window.m_plcDock->geometry() == readableGeometry, "reopening a readable PLC panel preserves its geometry");
    window.m_plcDock->hide();
    window.hide();
    check(window.m_plcChannel->currentData().toInt() == 1, "CH2 default for the PLC setup");
    check(window.m_plcHighpass->isChecked(), "CP suppression enabled by default");
    check(window.m_plcBeacon->isChecked(), "full Beacon decoding enabled by default");
    window.m_plcChannel->setCurrentIndex(0);
    window.m_plcContinuous->setChecked(true);
    window.m_plcCapturePath = "test-busy"; // Queue must fill without discarding disk captures.
    WaveFrame rec;
    rec.seq = 2147483600;
    rec.running = false; rec.full = true; rec.recN = 4;
    rec.ch[0].valid = true; rec.ch[0].v = {0.25f, -0.5f, 0.125f, -0.25f};
    rec.ch[0].xinc = 1.0 / 75000000.0;
    rec.ch[1] = rec.ch[0];
    rec.ch[1].v = {-0.75f, 0.125f, -0.5f, 0.25f};
    rec.ch[1].xinc = 1.0 / 100000000.0;
    const QStringList previous = QDir(window.plcCaptureDirectory()).entryList(QDir::Files);
    window.handlePlcRecord(rec);
    check(window.m_plcSaved == 1 && window.m_plcPending.size() == 1, "raw capture saved while decoder busy");
    const QString first = window.m_plcPending.first().path;
    QFile raw(first); check(raw.open(QIODevice::ReadOnly), "raw capture opens");
    check(raw.size() == 16, "four float32 samples saved exactly");
    QDataStream input(&raw); input.setByteOrder(QDataStream::LittleEndian); input.setFloatingPointPrecision(QDataStream::SinglePrecision);
    for (float expected : rec.ch[0].v) { float value; input >> value; check(value == expected, "float32 voltage fidelity"); }
    raw.close();
    QFile meta(first + ".json"); check(meta.open(QIODevice::ReadOnly), "metadata present");
    const QJsonObject data = QJsonDocument::fromJson(meta.readAll()).object(); meta.close();
    check(data.value("sample_rate_hz").toDouble() == 75000000.0, "actual sample rate retained");
    check(data.value("full_raw").toBool(), "raw status retained");
    check(data.value("channel").toInt() == 1, "CH1 metadata retained");
    check(data.value("decoder_highpass_hz").toInt() == 1800000, "high-pass choice recorded without altering raw samples");
    check(!data.value("received_utc").toString().isEmpty(), "UTC receipt time retained");
    window.handlePlcRecord(rec);
    check(window.m_plcSaved == 1, "same sequence not saved twice");
    window.m_plcChannel->setCurrentIndex(1);
    window.m_plcHighpass->setChecked(false);
    window.m_plcBeacon->setChecked(false);
    window.handlePlcRecord(rec);
    check(window.m_plcSaved == 2, "same sequence can be captured independently from CH2");
    const auto second = window.m_plcPending.at(1);
    check(second.channel == 1 && second.sampleRate == 100000000.0, "queued decoder receives CH2 sample rate and input");
    check(second.path.contains("_ch2_"), "CH2 filename identifies physical input");
    const auto firstArgs = window.plcDecodeArguments(window.m_plcPending.first(), "test-app");
    const auto secondArgs = window.plcDecodeArguments(second, "test-app");
    check(firstArgs.first().endsWith("plc_poc/decode_beacon.py"), "first queued capture retains full Beacon script");
    check(secondArgs.first().endsWith("plc_poc/decode_capture.py"), "second queued capture selects header-only script");
    check(data.value("decoder_script").toString() == "decode_beacon.py", "metadata records selected Beacon decoder");
    check(firstArgs.value(firstArgs.indexOf("--highpass-hz") + 1) == "1800000", "queued first capture keeps enabled filter after toggle");
    check(secondArgs.value(secondArgs.indexOf("--highpass-hz") + 1) == "0", "external coupling path disables high-pass explicitly");
    check(secondArgs.value(secondArgs.indexOf("--channel") + 1) == "2", "decoder args contain actual physical input");
    QFile raw2(second.path); check(raw2.open(QIODevice::ReadOnly), "CH2 raw capture opens");
    QDataStream input2(&raw2); input2.setByteOrder(QDataStream::LittleEndian); input2.setFloatingPointPrecision(QDataStream::SinglePrecision);
    for (float expected : rec.ch[1].v) { float value; input2 >> value; check(value == expected, "CH2 samples selected rather than CH1"); }
    raw2.close();
    QFile meta2(second.path + ".json"); check(meta2.open(QIODevice::ReadOnly), "CH2 metadata present");
    const QJsonObject data2 = QJsonDocument::fromJson(meta2.readAll()).object(); meta2.close();
    check(data2.value("channel").toInt() == 2 && data2.value("sample_rate_hz").toDouble() == 100000000.0, "CH2 metadata and rate retained");
    check(data2.value("decoder_script").toString() == "decode_capture.py", "metadata records header-only decoder");
    check(data2.value("decoder_highpass_hz").toInt(-1) == 0, "disabled filter recorded in CH2 metadata");
    window.handlePlcRecord(rec);
    window.m_plcChannel->setCurrentIndex(0); window.handlePlcRecord(rec);
    check(window.m_plcSaved == 2, "duplicate suppression is per input after switching channels");
    window.m_plcChannel->setCurrentIndex(1);
    ++rec.seq; rec.running = true; window.handlePlcRecord(rec); rec.running = false;
    check(window.m_plcSaved == 2, "running frame rejected");
    rec.ch[1].stride = 2; window.handlePlcRecord(rec); rec.ch[1].stride = 1;
    check(window.m_plcSaved == 2, "decimated CH2 frame rejected");
    for (unsigned i = 0; i < 7; ++i) { ++rec.seq; window.handlePlcRecord(rec); }
    check(window.m_plcSaved == 9, "all captures saved despite full queue");
    check(window.m_plcPending.size() == 8 && window.m_plcDeferred == 1, "decode queue bounded at eight");
    QJsonObject beaconResult{{"status", "valid_beacon"}, {"header_crc_ok", true}, {"payload_crc_ok", true},
                             {"payload_decoded", true}, {"beacon", QJsonObject{{"network_id_hex", "541d9416df6600"},
                             {"source_tei", 1}, {"management_entry_count", 3}}}};
    check(window.plcOutcomeText(beaconResult).contains("BEACON VERIFIED"), "fully verified Beacon gets positive summary");
    check(window.plcOutcomeText(beaconResult).contains("541d9416df6600"), "verified network ID is shown");
    beaconResult["payload_crc_ok"] = false;
    check(!window.plcOutcomeText(beaconResult).contains("BEACON VERIFIED"), "failed payload CRC cannot claim Beacon success");
    beaconResult["payload_crc_ok"] = true; beaconResult["header_crc_ok"] = false;
    check(!window.plcOutcomeText(beaconResult).contains("BEACON VERIFIED"), "failed header CRC cannot claim Beacon success");
    window.m_plcCapturePath.clear(); window.m_plcPending.clear();
    const auto liveArgs = window.plcLiveArguments("test-app", "COM_TEST", 1, "test-output");
    check(liveArgs.value(liveArgs.indexOf("--port") + 1) == "COM_TEST", "live backend uses explicit current port");
    check(liveArgs.value(liveArgs.indexOf("--channel") + 1) == "2", "live backend gets physical channel");
    QJsonObject liveCapture{{"type", "capture"}, {"path", "capture.f32"}, {"sequence", 42}, {"captured", 1},
                            {"received_utc", "2026-12-05T12:34:56.789+00:00"}, {"queued", true}};
    const QByteArray captureLine = QJsonDocument(liveCapture).toJson(QJsonDocument::Compact) + '\n';
    window.readPlcLive(captureLine.left(17));
    check(window.m_plcLiveTable->rowCount() == 0, "fragmented JSON is buffered until newline");
    window.readPlcLive(captureLine.mid(17));
    check(window.m_plcLiveTable->rowCount() == 1, "fragmented JSON event reconstructed once");
    check(window.m_plcLiveTable->item(0, 0)->text().endsWith(":56.789"), "receipt timestamp keeps millisecond resolution");
    beaconResult["header_crc_ok"] = true;
    QJsonObject liveBeacon{{"type", "beacon"}, {"path", "capture.f32"}, {"sequence", 42}, {"result", beaconResult}};
    window.handlePlcLiveEvent(liveBeacon);
    check(window.m_plcLiveTable->rowCount() == 1, "decode updates capture row without duplicate");
    check(window.m_plcLiveTable->item(0, 5)->text() == "541d9416df6600", "verified live Beacon exposes NID");
    check(window.m_plcLiveVerified == 1, "verified counter incremented");
    window.handlePlcLiveEvent(liveBeacon);
    check(window.m_plcLiveVerified == 1, "duplicate result does not inflate verified counter");
    beaconResult["payload_crc_ok"] = false; liveBeacon["result"] = beaconResult;
    window.handlePlcLiveEvent(liveBeacon);
    check(window.m_plcLiveTable->item(0, 5)->text() == "-", "bad payload CRC hides NID");
    check(window.m_plcLiveTable->item(0, 6)->text() == "-", "bad payload CRC hides source TEI");
    beaconResult["payload_crc_ok"] = true; beaconResult["header_crc_ok"] = false; liveBeacon["result"] = beaconResult;
    window.handlePlcLiveEvent(liveBeacon);
    check(!window.m_plcLiveTable->item(0, 2)->text().contains("VERIFIED"), "bad header CRC blocks live verified label");
    beaconResult["header_crc_ok"] = true; beaconResult["status"] = "payload_crc_failed"; liveBeacon["result"] = beaconResult;
    window.handlePlcLiveEvent(liveBeacon);
    check(window.m_plcLiveTable->item(0, 5)->text() == "-", "inconsistent result status blocks verified network fields");
    window.readPlcLive("not json\n[]\n");
    check(window.m_plcLiveTable->rowCount() == 1, "malformed events cannot create rows");
    window.readPlcLive(QByteArray(1024 * 1024 + 1, 'x'));
    check(window.m_plcLiveBuffer.isEmpty() && window.m_plcLiveDropLine, "oversized partial line has bounded storage");
    window.readPlcLive("junk\n");
    for (int i = 0; i < 105; ++i) {
        liveCapture["path"] = QString("capture-%1.f32").arg(i); liveCapture["sequence"] = i;
        window.readPlcLive(QJsonDocument(liveCapture).toJson(QJsonDocument::Compact) + '\n');
    }
    check(window.m_plcLiveTable->rowCount() == 100, "live history bounded to latest 100 captures");
    check(window.m_plcLiveTable->item(0, 1)->text() == "5", "oldest capture evicted first");
    check(window.m_plcLiveTable->item(99, 0)->data(Qt::UserRole).toString().contains("capture-104.f32"), "raw capture path available in details");

    // Disconnect all serial commands from the real worker. The fake process has
    // no serial code: this test must never open the attached meter.
    QObject::disconnect(&window, nullptr, window.m_client, nullptr);
    int opens = 0, closes = 0, pumpStops = 0;
    QString openedPort;
    QObject::connect(&window, &MainWindow::wantOpen, &window, [&](const QString &port) { ++opens; openedPort = port; });
    QObject::connect(&window, &MainWindow::wantClose, &window, [&] { ++closes; });
    QObject::connect(&window, &MainWindow::wantPumpStop, &window, [&] { ++pumpStops; });
    const QString fakePath = settings.filePath("fake_backend.py");
    QFile fake(fakePath); check(fake.open(QIODevice::WriteOnly), "create fake backend");
    fake.write(R"PY(import json,sys,time
event={'type':'capture','path':'fake.f32','sequence':77,'captured':1,'queued':True,'received_utc':'2026-12-05T12:34:56.789Z'}
line=json.dumps(event)+'\n'
sys.stdout.write(line[:23]);sys.stdout.flush();time.sleep(.03)
sys.stdout.write(line[23:]);sys.stdout.flush()
print(json.dumps({'type':'beacon','path':'fake.f32','sequence':77,'result':{'status':'valid_beacon','header_crc_ok':True,'payload_crc_ok':True,'payload_decoded':True,'beacon':{'network_id_hex':'541d9416df6600','source_tei':1}}}),flush=True)
assert sys.stdin.readline().strip()=='STOP'
print(json.dumps({'type':'stopped','restored':'fail' not in sys.argv}),flush=True)
time.sleep(.15)
)PY");
    fake.close();
    window.m_online = true;
    window.beginPlcLive("python", {"-u", fakePath}, "COM_TEST");
    check(window.m_plcLiveActive && window.m_plcLiveWaitingForClose, "live waits for prior serial owner");
    check(window.m_plcLiveProcess->state() == QProcess::NotRunning, "backend cannot start before serial close acknowledgment");
    check(closes == 1 && pumpStops == 1 && !window.m_reTimer->isActive(), "handoff stops pump and reconnect timer");
    window.autoConnect(); window.toggleConnect();
    check(opens == 0, "reconnect and Connect blocked while backend owns port");
    window.onClosed();
    check(until([&] { return window.m_plcLiveVerified == 1; }), "fake process delivers fragmented capture and verified Beacon");
    window.handlePlcLiveEvent(QJsonObject{{"type", "capture"}, {"path", "fake-queued.f32"}, {"queued", true}});
    window.handlePlcLiveEvent(QJsonObject{{"type", "capture"}, {"path", "fake-decoding.f32"}, {"queued", true}});
    window.handlePlcLiveEvent(QJsonObject{{"type", "decode_start"}, {"path", "fake-decoding.f32"}});
    window.stopPlcLive(); window.stopPlcLive();
    check(until([&] { return window.m_plcLiveSawStopped; }), "graceful STOP sent on stdin");
    check(opens == 0 && window.m_plcLiveActive, "stopped event alone cannot release serial ownership");
    check(until([&] { return !window.m_plcLiveActive; }), "live finishes after process exit");
    check(opens == 1 && openedPort == "COM_TEST", "confirmed restoration reconnects exact borrowed port once");
    check(window.m_plcLiveTable->item(0, 2)->text() == "VERIFIED Beacon", "Stop preserves completed Beacon results");
    check(window.m_plcLiveTable->item(1, 2)->text() == "Saved for later" && window.m_plcLiveTable->item(2, 2)->text() == "Saved for later", "Stop marks pending and active decodes as saved for later");
    check(window.m_plcLiveTable->item(2, 0)->data(Qt::UserRole).toString().contains("decode_deferred_at_session_end"), "deferred decode recorded in row details");
    check(window.m_plcLiveStart->isEnabled() && !window.m_plcLiveStop->isEnabled(), "controls recover after Stop");
    window.m_online = true;
    window.beginPlcLive("python", {"-u", fakePath, "fail"}, "COM_TEST");
    window.onClosed();
    check(until([&] { return window.m_plcLiveVerified == 1; }), "second fake session starts");
    window.stopPlcLive();
    check(until([&] { return !window.m_plcLiveActive; }), "failed restoration session finishes");
    check(opens == 1 && window.m_userClose, "unconfirmed restoration prevents automatic reconnect");
    window.m_online = true;
    window.beginPlcLive("python", {"-u", fakePath}, "COM_TEST");
    window.stopPlcLive(); window.onClosed();
    check(!window.m_plcLiveActive && opens == 2, "Stop before serial handoff cancels launch safely");
    check(window.m_plcLiveProcess->state() == QProcess::NotRunning, "cancelled handoff never launches backend");
    window.m_online = true;
    window.beginPlcLive(settings.filePath("missing-python.exe"), {}, "COM_TEST");
    window.onClosed();
    check(until([&] { return !window.m_plcLiveActive; }), "missing Python handled without hanging ownership");
    check(opens == 3, "FailedToStart reconnects since backend never touched scope");
    window.m_online = true;
    window.beginPlcLive("python", {"-u", fakePath}, "COM_TEST");
    window.onClosed();
    check(until([&] { return window.m_plcLiveVerified == 1; }), "close test starts fake backend");
    window.close();
    check(window.m_plcLiveCloseAfter && window.m_plcLiveActive && window.m_plcLiveStopping, "window close waits for graceful backend shutdown");
    check(until([&] { return !window.m_plcLiveActive; }), "window close waits until backend is finished");
    check(opens == 3, "window close does not reconnect after restoration");
    window.m_userClose = true;
    const QFileInfoList files = QDir(window.plcCaptureDirectory()).entryInfoList({"*seq21474836*"}, QDir::Files);
    for (const QFileInfo &f : files) if (!previous.contains(f.fileName())) QFile::remove(f.absoluteFilePath());
    std::puts("PASS: manual capture regression; live fragmented/oversized JSONL, CRC-gated fields, bounded history, fake subprocess STOP, exclusive serial handoff, safe reconnect, failed restoration, cancelled handoff, missing backend, graceful window close");
    return 0;
}
