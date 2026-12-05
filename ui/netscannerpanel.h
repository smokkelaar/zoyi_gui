#pragma once
#include <QWidget>
#include <QJsonObject>
#include <QVector>
#include <QProcess>
#include <QElapsedTimer>
class QLabel;
class QComboBox;
class QDoubleSpinBox;
class QPushButton;
class QTableWidget;
class QPlainTextEdit;
class QTabWidget;
class QTimer;

// Linear units; missing samples break the path. Gestures change the displayed
// ranges only and never change the physical ADC range or analysis resolution.
class NetPlot : public QWidget {
public:
    explicit NetPlot(QWidget *parent = nullptr);
    void setTrace(const QVector<double> &x, const QVector<double> &y, const QString &unit, bool trend = false);
    void resetView();
    void zoom(double factor, const QPointF &anchor);
    double visibleWidth() const { return m_x1 - m_x0; }
protected:
    bool event(QEvent *) override;
    void paintEvent(QPaintEvent *) override;
    void wheelEvent(QWheelEvent *) override;
    void mousePressEvent(QMouseEvent *) override;
    void mouseMoveEvent(QMouseEvent *) override;
    void mouseReleaseEvent(QMouseEvent *) override;
private:
    QRectF plotRect() const;
    void pan(const QPointF &delta);
    QVector<double> m_x, m_y;
    QString m_unit;
    double m_x0=0, m_x1=10, m_y0=0, m_y1=1, m_fullX=10, m_fullY=1;
    bool m_trend=false, m_zoomed=false, m_drag=false, m_touch=false;
    QPointF m_last, m_hover;
    double m_touchDistance=0;
};

class NetScannerPanel : public QWidget {
    Q_OBJECT
public:
    explicit NetScannerPanel(QWidget *parent = nullptr);
    ~NetScannerPanel() override;
    void prepare(bool synthetic, const QString &output);
    void launch(const QString &program, const QStringList &arguments, const QString &workingDirectory);
    void stop();
    void cancelPending();
    void setStatus(const QString &message);
    bool active() const { return m_active; }
    bool stopping() const { return m_stopping; }
    int channel() const;
    double voltageFactor() const;
    void setAvailable(bool available);
    void readEvents(const QByteArray &bytes);
    void handleEvent(const QJsonObject &event);
    static QString quality(unsigned flags, bool valid);
signals:
    void startRequested(bool synthetic);
    void stopRequested();
    void sessionFinished(bool restored);
private:
    void controls();
    void refreshPlots();
    void appendHistory(const QJsonObject &result, double elapsed, const QString &utc);
    void complete(bool restored);
    void checkStale(qint64 ageMs = -1);
    struct Row { QJsonObject result; double elapsed=0; QString utc; };
    QComboBox *m_channel=nullptr, *m_metric=nullptr;
    QDoubleSpinBox *m_factor=nullptr;
    QPushButton *m_start=nullptr, *m_stop=nullptr, *m_demo=nullptr;
    QLabel *m_status=nullptr, *m_live=nullptr, *m_quality=nullptr, *m_metrics=nullptr;
    NetPlot *m_spectrum=nullptr, *m_trend=nullptr;
    QTabWidget *m_tabs=nullptr;
    QTableWidget *m_history=nullptr;
    QPlainTextEdit *m_details=nullptr, *m_log=nullptr;
    QProcess *m_process=nullptr;
    QTimer *m_refreshTimer=nullptr;
    QElapsedTimer m_measurementAge;
    bool m_stale=false;
    QByteArray m_buffer;
    QString m_output;
    QVector<Row> m_rows;
    QJsonObject m_latest;
    double m_lastRow=-20;
    bool m_active=false, m_stopping=false, m_synthetic=false, m_available=true;
    bool m_restored=false, m_sawStopped=false, m_dropLine=false, m_rowEvents=false, m_failed=false;
};
