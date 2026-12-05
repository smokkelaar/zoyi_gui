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
#include <QtPlugin>
#include "core/framepump.h"
#include "core/mcpserver.h"
#define private public
#include "ui/mainwindow.h"
#undef private
#include <cstdio>
#include <cstdlib>
Q_IMPORT_PLUGIN(QWindowsIntegrationPlugin)
static void check(bool value, const char *what) {
    if (!value) { std::fprintf(stderr, "FAIL: %s\n", what); std::exit(1); }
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
    const QFileInfoList files = QDir(window.plcCaptureDirectory()).entryInfoList({"*seq21474836*"}, QDir::Files);
    for (const QFileInfo &f : files) if (!previous.contains(f.fileName())) QFile::remove(f.absoluteFilePath());
    std::puts("PASS: CH1/CH2 selection, capture persistence, float32 fidelity, metadata, filter/decoder CLI snapshots, dual-CRC Beacon summary, per-channel deduplication, raw validation, bounded queue");
    return 0;
}
