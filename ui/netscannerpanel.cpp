#include "netscannerpanel.h"
#include <QComboBox>
#include <QDoubleSpinBox>
#include <QPushButton>
#include <QLabel>
#include <QVBoxLayout>
#include <QHBoxLayout>
#include <QTabWidget>
#include <QTableWidget>
#include <QHeaderView>
#include <QPlainTextEdit>
#include <QScrollBar>
#include <QScroller>
#include <QDesktopServices>
#include <QUrl>
#include <QJsonDocument>
#include <QJsonArray>
#include <QPainter>
#include <QPainterPath>
#include <QMouseEvent>
#include <QWheelEvent>
#include <QTouchEvent>
#include <QNativeGestureEvent>
#include <QLineF>
#include <QTimer>
#include <QDateTime>
#include <QSettings>
#include <algorithm>
#include <cmath>

namespace {
double number(const QJsonValue &v) { return v.isDouble() ? v.toDouble() : qQNaN(); }
QString display(double v, int digits=5) { return std::isfinite(v) ? QString::number(v, 'g', digits) : QStringLiteral("--"); }
QString unit(int m) { return m==1 ? QStringLiteral("mHz") : m==2 ? QStringLiteral("V") : QStringLiteral("%"); }
double metricValue(const QJsonObject &r, const char *key, int m) {
    const auto a=r.value(QLatin1String(key)).toArray(); return m<a.size() ? number(a[m]) : qQNaN();
}
QVector<double> numbers(const QJsonArray &a) { QVector<double> v; v.reserve(a.size()); for (const auto &n:a) v.append(number(n)); return v; }
}

NetPlot::NetPlot(QWidget *parent):QWidget(parent) {
    setMinimumSize(320,210); setMouseTracking(true); setAttribute(Qt::WA_AcceptTouchEvents);
    setToolTip(tr("Spread fingers to zoom in; pinch together to zoom out. Drag to pan. Double-click or Reset view to fit. Display zoom does not improve ADC resolution."));
}
QRectF NetPlot::plotRect() const { return QRectF(62,18,qMax(1,width()-80),qMax(1,height()-58)); }
void NetPlot::setTrace(const QVector<double> &x,const QVector<double> &y,const QString &u,bool trend) {
    const bool changed=m_trend!=trend || m_unit!=u;
    m_x=x; m_y=y; m_unit=u; m_trend=trend; m_fullX=trend?24:10; m_fullY=0;
    for (double v:y) if(std::isfinite(v)) m_fullY=qMax(m_fullY,v);
    m_fullY=m_fullY>0 ? m_fullY*1.12 : 1;
    if(changed || !m_zoomed) resetView(); else update();
}
void NetPlot::resetView() { m_zoomed=false; m_x0=m_y0=0; m_x1=m_fullX; m_y1=m_fullY; update(); }
void NetPlot::zoom(double factor,const QPointF &anchor) {
    if(!std::isfinite(factor)||factor<=0) return;
    const auto r=plotRect(); const double fx=qBound(0.,(anchor.x()-r.left())/r.width(),1.);
    const double fy=qBound(0.,(r.bottom()-anchor.y())/r.height(),1.);
    const double oldX=m_x1-m_x0,oldY=m_y1-m_y0;
    const double nx=qBound(m_fullX/10000,oldX/factor,m_fullX*2);
    const double ny=qBound(m_fullY/10000,oldY/factor,m_fullY*2);
    m_x0+=fx*(oldX-nx); m_x1=m_x0+nx; m_y0+=fy*(oldY-ny); m_y1=m_y0+ny;
    m_zoomed=true; update();
}
void NetPlot::pan(const QPointF &d) {
    const auto r=plotRect(); const double dx=-d.x()/r.width()*(m_x1-m_x0),dy=d.y()/r.height()*(m_y1-m_y0);
    m_x0+=dx; m_x1+=dx; m_y0+=dy; m_y1+=dy; m_zoomed=true; update();
}
void NetPlot::paintEvent(QPaintEvent *) {
    QPainter p(this); p.fillRect(rect(),QColor("#0b1120")); p.setRenderHint(QPainter::Antialiasing);
    const auto r=plotRect(); const auto xAt=[&](double v){return r.left()+(v-m_x0)/(m_x1-m_x0)*r.width();};
    const auto yAt=[&](double v){return r.bottom()-(v-m_y0)/(m_y1-m_y0)*r.height();};
    p.save(); p.setClipRect(r);
    if(!m_trend) p.fillRect(QRectF(QPointF(xAt(3),r.top()),QPointF(xAt(4),r.bottom())),QColor(34,211,238,24));
    p.restore();
    for(int i=0;i<=4;++i) {
        const double x=r.left()+r.width()*i/4,y=r.top()+r.height()*i/4;
        p.setPen(QColor("#253247")); p.drawLine(QPointF(x,r.top()),QPointF(x,r.bottom())); p.drawLine(QPointF(r.left(),y),QPointF(r.right(),y));
        p.setPen(QColor("#94a3b8"));
        p.drawText(QRectF(x-24,r.bottom()+5,48,20),Qt::AlignCenter,display(m_x0+(m_x1-m_x0)*i/4,4));
        p.drawText(QRectF(1,y-10,56,20),Qt::AlignRight|Qt::AlignVCenter,display(m_y1-(m_y1-m_y0)*i/4,4));
    }
    p.setPen(QColor("#e2e8f0")); p.drawText(QRectF(r.left(),height()-19,r.width(),18),Qt::AlignCenter,
        m_trend ? tr("Elapsed time (hours) — 3–4 Hz band RMS [%1]").arg(m_unit) : tr("Frequency (Hz) — %1 peak; shaded band 3–4 Hz").arg(m_unit));
    p.save(); p.setClipRect(r); QPainterPath path; bool connected=false; int points=0;
    for(int i=0;i<qMin(m_x.size(),m_y.size());++i) {
        if(!std::isfinite(m_x[i])||!std::isfinite(m_y[i])) {connected=false; continue;}
        const QPointF point(xAt(m_x[i]),yAt(m_y[i]));
        if(connected) path.lineTo(point); else path.moveTo(point);
        connected=true; ++points;
    }
    p.setPen(QPen(QColor("#22d3ee"),1.5)); p.drawPath(path);
    if(points==1) for(int i=0;i<m_y.size();++i) if(std::isfinite(m_y[i])) p.drawEllipse(QPointF(xAt(m_x[i]),yAt(m_y[i])),2,2);
    if(!points) {p.setPen(QColor("#94a3b8"));p.drawText(r,Qt::AlignCenter,tr("Waiting for valid data; gaps stay empty"));}
    p.restore();
    if(r.contains(m_hover) && !m_x.isEmpty()) {
        const double at=m_x0+(m_hover.x()-r.left())/r.width()*(m_x1-m_x0);
        auto it=std::lower_bound(m_x.cbegin(),m_x.cend(),at); const int i=qMin(int(it-m_x.cbegin()),int(m_x.size())-1);
        if(i<m_y.size()) {p.setPen(QColor("#fbbf24"));p.drawText(r.adjusted(6,4,-6,-4),Qt::AlignTop|Qt::AlignRight,
            QStringLiteral("%1 %2: %3 %4").arg(display(m_x[i]),m_trend?QStringLiteral("h"):QStringLiteral("Hz"),display(m_y[i]),m_unit));}
    }
}
void NetPlot::wheelEvent(QWheelEvent *e) { zoom(std::pow(1.0015,e->angleDelta().y()),e->position()); e->accept(); }
void NetPlot::mousePressEvent(QMouseEvent *e) { if(e->button()==Qt::LeftButton){m_drag=true;m_last=e->position();e->accept();} }
void NetPlot::mouseMoveEvent(QMouseEvent *e) {m_hover=e->position(); if(m_drag)pan(m_hover-m_last);m_last=m_hover;update();}
void NetPlot::mouseReleaseEvent(QMouseEvent *) {m_drag=false;}
bool NetPlot::event(QEvent *e) {
    if(e->type()==QEvent::MouseButtonDblClick) {resetView();return true;}
    if(e->type()==QEvent::TouchBegin||e->type()==QEvent::TouchUpdate||e->type()==QEvent::TouchEnd||e->type()==QEvent::TouchCancel) {
        auto *t=static_cast<QTouchEvent *>(e); QVector<QPointF> points;
        for(const auto &point:t->points()) if(point.state()!=QEventPoint::Released)points.append(point.position());
        if(e->type()==QEvent::TouchBegin) {m_touch=true;m_touchDistance=0;m_drag=false;}
        if(points.size()>=2) {
            const QPointF mid=(points[0]+points[1])/2; const double distance=QLineF(points[0],points[1]).length();
            if(m_touchDistance>10 && distance>10) {zoom(distance/m_touchDistance,m_last);pan(mid-m_last);}
            m_touchDistance=distance;m_last=mid;
        } else if(points.size()==1) {if(e->type()!=QEvent::TouchBegin && m_touchDistance==0)pan(points[0]-m_last);m_last=points[0];m_touchDistance=0;}
        if(e->type()==QEvent::TouchEnd||e->type()==QEvent::TouchCancel){m_touch=false;m_touchDistance=0;}
        e->accept();return true;
    }
    if(e->type()==QEvent::NativeGesture&&!m_touch) {
        auto *g=static_cast<QNativeGestureEvent *>(e);
        if(g->gestureType()==Qt::ZoomNativeGesture){zoom(1+g->value(),g->position());e->accept();return true;}
    }
    return QWidget::event(e);
}

NetScannerPanel::NetScannerPanel(QWidget *parent):QWidget(parent) {
    auto *layout=new QVBoxLayout(this);
    auto *help=new QLabel(tr("NET scanner • 24-hour PC log. Use an isolated, rated low-voltage measurement adapter. Never connect BNC directly to mains. AM and FM reveal modulation of 50 Hz; Residual shows additive low-frequency voltage after carrier removal."),this);
    help->setWordWrap(true);layout->addWidget(help);
    auto *options=new QHBoxLayout;
    options->addWidget(new QLabel(tr("Input"),this));m_channel=new QComboBox(this);m_channel->addItems({"CH1","CH2"});options->addWidget(m_channel);
    options->addWidget(new QLabel(tr("Voltage factor"),this));m_factor=new QDoubleSpinBox(this);m_factor->setRange(.001,10000);m_factor->setDecimals(6);m_factor->setValue(1);
    m_factor->setToolTip(tr("Optional external adapter conversion, multiplied after the scope's configured probe ratio. Leave 1 for the scope-referred input voltage. This is not a calibration certificate."));options->addWidget(m_factor);
    m_metric=new QComboBox(this);m_metric->addItems({tr("AM amplitude (%)"),tr("FM frequency (mHz)"),tr("Residual voltage (V)")});options->addWidget(m_metric,1);
    auto *reset=new QPushButton(tr("Reset view"),this);options->addWidget(reset);layout->addLayout(options);
    auto *buttons=new QHBoxLayout;m_start=new QPushButton(tr("Start 24h live"),this);m_stop=new QPushButton(tr("Stop and restore"),this);m_demo=new QPushButton(tr("Synthetic demo"),this);
    auto *folder=new QPushButton(tr("Open session folder"),this);
    for(auto *b:{m_start,m_stop,m_demo,folder}){b->setMinimumHeight(36);buttons->addWidget(b);}layout->addLayout(buttons);
    m_status=new QLabel(tr("Ready. Connect in Scope mode, or try the synthetic demo without hardware."),this);m_status->setWordWrap(true);m_status->setTextFormat(Qt::PlainText);layout->addWidget(m_status);
    m_live=new QLabel(this);m_live->setWordWrap(true);layout->addWidget(m_live);
    m_metrics=new QLabel(this);m_metrics->setWordWrap(true);m_metrics->setToolTip(tr("Band RMS integrates 3–4 Hz. Peak is the strongest 0–10 Hz tone. Noise is a median FFT-bin amplitude estimate, not calibrated sensitivity or an alarm threshold."));layout->addWidget(m_metrics);
    m_quality=new QLabel(this);m_quality->setWordWrap(true);layout->addWidget(m_quality);
    m_tabs=new QTabWidget(this);m_spectrum=new NetPlot(m_tabs);m_trend=new NetPlot(m_tabs);
    m_tabs->addTab(m_spectrum,tr("0–10 Hz spectrum"));m_tabs->addTab(m_trend,tr("24h trend"));
    auto *historyPage=new QWidget(m_tabs);auto *historyLayout=new QVBoxLayout(historyPage);
    m_history=new QTableWidget(0,7,historyPage);m_history->setHorizontalHeaderLabels({tr("PC UTC time"),tr("Elapsed"),tr("AM RMS %"),tr("FM RMS mHz"),tr("Residual RMS V"),tr("RMS V / Hz"),tr("Quality")});
    m_history->setEditTriggers(QAbstractItemView::NoEditTriggers);m_history->setSelectionBehavior(QAbstractItemView::SelectRows);m_history->setSelectionMode(QAbstractItemView::SingleSelection);
    m_history->horizontalHeader()->setSectionResizeMode(QHeaderView::ResizeToContents);m_history->horizontalHeader()->setStretchLastSection(true);m_history->verticalHeader()->hide();
    m_history->setToolTip(tr("One saved record every 20 seconds, up to 24 hours. Select a row for fixed details; incoming data does not move your selection. Times are host timestamps, not certified grid time."));
    QScroller::grabGesture(m_history->viewport(),QScroller::TouchGesture);historyLayout->addWidget(m_history,3);
    m_details=new QPlainTextEdit(historyPage);m_details->setReadOnly(true);historyLayout->addWidget(m_details,1);m_tabs->addTab(historyPage,tr("Saved history"));layout->addWidget(m_tabs,1);
    m_log=new QPlainTextEdit(this);m_log->setReadOnly(true);m_log->setMaximumBlockCount(300);m_log->setMaximumHeight(80);layout->addWidget(m_log);
    connect(m_start,&QPushButton::clicked,this,[this]{emit startRequested(false);});connect(m_demo,&QPushButton::clicked,this,[this]{emit startRequested(true);});connect(m_stop,&QPushButton::clicked,this,&NetScannerPanel::stopRequested);
    connect(folder,&QPushButton::clicked,this,[this]{if(!m_output.isEmpty())QDesktopServices::openUrl(QUrl::fromLocalFile(m_output));});
    connect(reset,&QPushButton::clicked,this,[this]{m_spectrum->resetView();m_trend->resetView();});
    connect(m_metric,QOverload<int>::of(&QComboBox::currentIndexChanged),this,[this]{refreshPlots();m_spectrum->resetView();m_trend->resetView();});
    connect(m_history,&QTableWidget::itemSelectionChanged,this,[this]{const int row=m_history->currentRow();if(row>=0&&row<m_rows.size())m_details->setPlainText(QString::fromUtf8(QJsonDocument(m_rows[row].result).toJson(QJsonDocument::Indented)));});
    m_process=new QProcess(this);
    m_refreshTimer=new QTimer(this);m_refreshTimer->setSingleShot(true);m_refreshTimer->setInterval(100);
    connect(m_refreshTimer,&QTimer::timeout,this,&NetScannerPanel::refreshPlots);
    auto *staleTimer=new QTimer(this);staleTimer->setInterval(500);
    connect(staleTimer,&QTimer::timeout,this,[this]{checkStale();});staleTimer->start();
    connect(m_process,&QProcess::readyReadStandardOutput,this,[this]{readEvents(m_process->readAllStandardOutput());});
    connect(m_process,&QProcess::readyReadStandardError,this,[this]{m_log->appendPlainText(QString::fromUtf8(m_process->readAllStandardError().left(16384)));});
    connect(m_process,&QProcess::started,this,[this]{if(m_stopping)m_process->write("stop\n");});
    connect(m_process,&QProcess::errorOccurred,this,[this](QProcess::ProcessError e){if(e==QProcess::FailedToStart){m_failed=true;setStatus(tr("NET backend could not start: %1").arg(m_process->errorString()));complete(true);}});
    connect(m_process,QOverload<int,QProcess::ExitStatus>::of(&QProcess::finished),this,[this](int code,QProcess::ExitStatus exit){
        readEvents(m_process->readAllStandardOutput());if(!m_buffer.isEmpty())readEvents("\n");
        if(code!=0||exit!=QProcess::NormalExit||!m_sawStopped){m_failed=true;setStatus(tr("NET backend failed. See the log; check Python, NumPy and pyserial are installed."));}
        complete(m_synthetic||(m_sawStopped&&m_restored&&exit==QProcess::NormalExit));
    });
    controls();
}
NetScannerPanel::~NetScannerPanel(){if(m_process->state()!=QProcess::NotRunning){m_process->disconnect(this);m_process->write("stop\n");if(!m_process->waitForFinished(3000)){m_process->kill();m_process->waitForFinished(1000);}}}
int NetScannerPanel::channel()const{return m_channel->currentIndex()+1;}
double NetScannerPanel::voltageFactor()const{return m_factor->value();}
void NetScannerPanel::setAvailable(bool value){m_available=value;controls();}
void NetScannerPanel::controls(){m_start->setEnabled(m_available&&!m_active);m_demo->setEnabled(m_available&&!m_active);m_stop->setEnabled(m_active&&!m_stopping);m_channel->setEnabled(!m_active);m_factor->setEnabled(!m_active);}
void NetScannerPanel::setStatus(const QString &s){m_status->setText((m_synthetic?tr("SYNTHETIC DEMO — "):QString())+s);}
void NetScannerPanel::prepare(bool synthetic,const QString &output){m_active=true;m_stopping=m_restored=m_sawStopped=m_dropLine=m_rowEvents=m_stale=m_failed=false;m_measurementAge.invalidate();m_synthetic=synthetic;m_output=output;m_buffer.clear();m_rows.clear();m_history->setRowCount(0);m_details->clear();m_latest={};m_lastRow=-20;m_log->clear();m_quality->clear();m_live->clear();refreshPlots();setStatus(tr("Preparing session…"));controls();}
void NetScannerPanel::launch(const QString &program,const QStringList &arguments,const QString &directory){m_process->setWorkingDirectory(directory);m_process->setProgram(program);m_process->setArguments(arguments);m_process->start();}
void NetScannerPanel::stop(){if(!m_active||m_stopping)return;m_stopping=true;controls();setStatus(tr("Stopping and restoring original scope settings…"));if(m_process->state()==QProcess::Running)m_process->write("stop\n");QTimer::singleShot(45000,this,[this]{if(m_active&&m_stopping)setStatus(tr("Still waiting for backend restoration. Keep the scope connected; reconnect is held until restoration is confirmed."));});}
void NetScannerPanel::cancelPending(){setStatus(tr("Start cancelled before device settings changed."));complete(true);}
void NetScannerPanel::complete(bool restored){if(!m_active)return;m_active=false;controls();if(!restored)setStatus(tr("Stopped without confirmed restoration. Inspect scope settings before reconnecting. Saved files remain available."));else if(m_sawStopped){if(m_failed)setStatus(m_synthetic?tr("Synthetic session failed; see the log. No scope was used."):tr("Session ended with an error; see the log. Scope restoration confirmed; files retained."));else setStatus(m_synthetic?tr("Synthetic session stopped; no scope was used. Saved examples and plots retained."):tr("Session stopped; files and displayed results retained. Scope restoration confirmed."));}emit sessionFinished(restored);}
QString NetScannerPanel::quality(unsigned f,bool valid){QStringList q;const std::pair<unsigned,const char*> flags[]={{1,"CLIPPED"},{2,"UNCALIBRATED"},{4,"AC: residual invalid"},{8,"LOW SIGNAL"},{16,"SHORT WINDOW"},{32,"Timing unverified"},{64,"INVALID INPUT"},{128,"NO 50 Hz"},{256,"Bandwidth limited"},{65536,"ACQUISITION GAP"},{131072,"STALE"},{262144,"INPUT CHANGED"},{524288,"Repeated frame"}};for(auto a:flags)if(f&a.first)q<<QLatin1String(a.second);if(!valid)q.prepend(QStringLiteral("No valid measurement"));return q.isEmpty()?QStringLiteral("Valid window"):q.join(QStringLiteral(" | "));}
void NetScannerPanel::checkStale(qint64 ageMs){
    if(!m_active||m_stopping||m_stale||!m_measurementAge.isValid())return;
    if(ageMs<0)ageMs=m_measurementAge.elapsed();
    if(ageMs<=5000)return;
    m_stale=true;m_live->setText(tr("STALE — no new capture for over 5 seconds; live values withheld. Saved history remains available."));
    m_quality->setText(quality(unsigned(m_latest.value("flags").toInt())|131072,false));
    m_quality->setStyleSheet(QStringLiteral("color:#fbbf24"));refreshPlots();
}
void NetScannerPanel::readEvents(const QByteArray &bytes){m_buffer.append(bytes);for(;;){const auto end=m_buffer.indexOf('\n');if(end<0)break;const auto line=m_buffer.left(end).trimmed();m_buffer.remove(0,end+1);if(m_dropLine||line.size()>1024*1024){m_dropLine=false;continue;}if(line.isEmpty())continue;QJsonParseError err;const auto doc=QJsonDocument::fromJson(line,&err);if(err.error!=QJsonParseError::NoError||!doc.isObject()){m_log->appendPlainText(tr("Ignored malformed NET backend event."));continue;}handleEvent(doc.object());}if(m_buffer.size()>1024*1024){m_buffer.clear();m_dropLine=true;m_log->appendPlainText(tr("Ignored oversized NET backend event."));}}
void NetScannerPanel::handleEvent(const QJsonObject &e){
    const auto type=e.value("type").toString();
    m_synthetic=m_synthetic||e.value("synthetic").toBool();
    if(type=="status"||type=="error"){if(type=="error")m_failed=true;setStatus(e.value("message").toString());m_log->appendPlainText(e.value("message").toString());return;}
    if(type=="stopped"){m_sawStopped=true;m_restored=e.value("restored").toBool();m_failed=m_failed||e.value("failed").toBool();m_log->appendPlainText(tr("Backend stopped; restored=%1; failed=%2").arg(m_restored).arg(e.value("failed").toBool()));return;}
    if(type=="row"){const auto r=e.value("row").toObject();appendHistory(r,r.value("elapsed_s").toDouble(),r.value("utc").toString());return;}
    if(type!="measurement")return;
    m_stale=false;m_measurementAge.start();
    m_latest=e.value("result").toObject();const auto summary=e.value("summary").toObject();
    const double elapsed=summary.value("elapsed_s").toDouble();
    setStatus(tr("Live %1 h / 24 h • coverage %2% • %3 gaps • %4 saved rows").arg(elapsed/3600.,0,'f',3).arg(summary.value("coverage_pct").toDouble(),0,'f',1).arg(summary.value("gaps").toInt()).arg(summary.value("rows").toInt()));
    const bool valid=m_latest.value("valid").toBool();const auto flags=unsigned(m_latest.value("flags").toInt());
    m_quality->setText(quality(flags,valid));m_quality->setStyleSheet(flags||!valid?QStringLiteral("color:#fbbf24"):QString());
    m_live->setText(tr("%1 V AC RMS • %2 Hz • %3 s window • resolution %4 Hz • adapter factor ×%5").arg(display(valid?number(m_latest.value("rms_volts")):qQNaN()),display(valid?number(m_latest.value("fundamental_hz")):qQNaN(),7),display(number(m_latest.value("duration_seconds"))),display(number(m_latest.value("resolution_hz"))),display(e.value("voltage_factor").toDouble(1))));
    refreshPlots();
}
void NetScannerPanel::appendHistory(const QJsonObject &r,double elapsed,const QString &utc){
    if(!std::isfinite(elapsed)||elapsed<0||m_rows.size()>=4321)return;
    if(!m_rows.isEmpty()&&elapsed<=m_rows.back().elapsed)return;
    const bool atEnd=m_history->verticalScrollBar()->value()>=m_history->verticalScrollBar()->maximum();
    m_rows.append({r,elapsed,utc});const int row=m_history->rowCount();m_history->insertRow(row);
    const auto flags=unsigned(r.value("flags").toInt());const bool valid=r.value("valid").toBool();
    QStringList cells{utc,QString::number(elapsed,'f',0)+" s",display(valid?metricValue(r,"band_rms",0):qQNaN()),display(valid?metricValue(r,"band_rms",1):qQNaN()),display(valid?metricValue(r,"band_rms",2):qQNaN()),display(valid?number(r.value("rms_volts")):qQNaN())+" / "+display(valid?number(r.value("fundamental_hz")):qQNaN()),quality(flags,valid)};
    for(int c=0;c<cells.size();++c){auto *item=new QTableWidgetItem(cells[c]);if(flags||!valid)item->setForeground(QColor("#fbbf24"));m_history->setItem(row,c,item);}
    if(atEnd&&m_history->currentRow()<0)m_history->scrollToBottom();
    // A resumed PC may receive all overdue 20-s rows together. Coalesce plots;
    // rebuilding the full 24-hour trace once per row would be quadratic.
    if(!m_refreshTimer->isActive())m_refreshTimer->start();
}
void NetScannerPanel::refreshPlots(){
    const int m=m_metric->currentIndex();const auto all=m_latest.value("spectra").toArray();
    const bool valid=m_latest.value("valid").toBool()&&!m_stale;QVector<double> x=numbers(m_latest.value("frequencies_hz").toArray()),y;
    const auto value=[&](const char *key){return display(valid?metricValue(m_latest,key,m):qQNaN());};
    m_metrics->setText(tr("3–4 Hz band: %1 %2 RMS • strongest peak: %3 Hz (%4 %2 peak) • median bin noise: %5 %2 peak").arg(value("band_rms"),unit(m),value("peak_hz"),value("peak_amplitude"),value("noise_floor")));
    if(valid&&m<all.size())y=numbers(all[m].toArray());
    if(x.size()!=y.size()){x.clear();y.clear();}
    m_spectrum->setTrace(x,y,unit(m));x.clear();y.clear();double last=-1;
    for(const auto &row:m_rows){if(last>=0&&row.elapsed-last>25){x.append((last+row.elapsed)/7200.);y.append(qQNaN());}x.append(row.elapsed/3600.);y.append(row.result.value("valid").toBool()?metricValue(row.result,"band_rms",m):qQNaN());last=row.elapsed;}
    m_trend->setTrace(x,y,unit(m),true);
}
