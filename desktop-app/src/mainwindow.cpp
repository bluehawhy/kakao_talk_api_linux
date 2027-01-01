#include "mainwindow.h"
#include "apiclient.h"
#include <QBoxLayout>
#include <QCryptographicHash>
#include <QDesktopServices>
#include <QFormLayout>
#include <QGroupBox>
#include <QGridLayout>
#include <QPainter>
#include <QLinearGradient>
#include <QRadialGradient>
#include <QProgressBar>
#include <QResizeEvent>
#include <QFrame>
#include <QSizePolicy>
#include <QFont>
#include <QJsonArray>
#include <QLabel>
#include <QLineEdit>
#include <QListWidget>
#include <QMessageBox>
#include <QPlainTextEdit>
#include <QMimeData>
#include <QKeyEvent>
#include <QInputMethodEvent>
#include <QTextBlock>
#include <QTextDocument>
#include <QPointer>
#include <QPushButton>
#include <QScrollArea>
#include <QScrollBar>
#include <QSettings>
#include <QRegularExpression>
#include <QSet>
#include <QHash>
#include <QSplitter>
#include <QTimer>
#include <QUrl>
#include <QUrlQuery>
#include <QUuid>

namespace {
// Paint a static frosted-glass backdrop. It deliberately remains an opaque
// native window: desktop compositor support and visibility differ across Wine,
// Windows and Linux. Translucency belongs to the cards, not text or hit targets.
class GlassCanvas final : public QWidget {
public:
    explicit GlassCanvas(QWidget *parent=nullptr):QWidget(parent) {
        setObjectName(QStringLiteral("glassCanvas"));
        setAttribute(Qt::WA_OpaquePaintEvent);
    }
protected:
    void paintEvent(QPaintEvent *) override {
        QPainter painter(this);
        QLinearGradient base(QPointF(0,0),QPointF(width(),height()));
        base.setColorAt(0,QColor("#edf7ff"));
        base.setColorAt(.55,QColor("#e8edf8"));
        base.setColorAt(1,QColor("#f9efea"));
        painter.fillRect(rect(),base);
        const auto glow=[&](QPointF center,qreal radius,QColor color){
            QRadialGradient g(center,radius);
            g.setColorAt(0,color);color.setAlpha(0);g.setColorAt(1,color);
            painter.fillRect(rect(),g);
        };
        glow(QPointF(width()*.09,height()*.05),qMax(width(),height())*.57,QColor(154,208,254,145));
        glow(QPointF(width()*.99,height()*.85),qMax(width(),height())*.47,QColor(255,211,155,150));
        glow(QPointF(width()*.72,height()*.02),qMax(width(),height())*.42,QColor(202,182,255,110));
    }
};
QString glassStyle() {
    return QStringLiteral(R"QSS(
QWidget { color: #172e49; selection-background-color:#345fc6; selection-color:#ffffff; }
QLabel { background: transparent; }
QLabel#appTitle { color:#122e4e; font-size:26px; font-weight:700; }
QLabel#appSubtitle { color:#405976; font-size:12px; }
QLabel#brandMark { background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #fff7bb,stop:1 #f7cf57);
  border:1px solid #eed28c; border-radius:16px; color:#402f0b; font-size:25px; font-weight:700; }
QLabel#roomTitle { color:#102f51; font-size:20px; font-weight:700; }
QLabel[role="section"] { color:#375675; font-size:13px; font-weight:700; }
QLabel#deviceStatus, QLabel#installationStatus {
 background:rgba(240,247,255,218); color:#254967;
 border:1px solid rgba(157,185,213,145); border-radius:8px; padding:7px;
}
QGroupBox {
 background:rgba(255,255,255,180); border:1px solid rgba(255,255,255,240);
 border-radius:15px; margin-top:10px; padding-top:10px; font-size:13px; font-weight:700;
}
QGroupBox::title { subcontrol-origin:margin; subcontrol-position:top left; left:12px;
  padding:1px 8px; color:#294b6c; background:#f3f8fe; border-radius:5px; }
QWidget#roomPanel, QWidget#chatPanel, QWidget#quickBar {
 background:rgba(255,255,255,165); border:1px solid rgba(255,255,255,245); border-radius:17px;
}
QFrame#headerPanel { background:transparent; border:none; }
QScrollArea#authScroll, QScrollArea#messageScroll, QWidget#authCards, QWidget#messages {
  background:transparent; border:none;
}
QLineEdit, QPlainTextEdit {
 background:rgba(255,255,255,225); border:1px solid #b5c8df; border-radius:9px;
 padding:7px 9px; color:#142d49; font-size:13px;
}
QLineEdit:focus, QPlainTextEdit:focus { border:2px solid #426bc5; padding:6px 8px; }
QLineEdit:disabled, QPlainTextEdit:disabled { background:#e3ebf4; color:#566a80; border-color:#c5d0de; }
QPushButton {
 background:rgba(255,255,255,220); color:#254869; border:1px solid #b8cbe0;
 border-radius:9px; padding:7px 12px; font-size:12px; font-weight:600;
}
QPushButton:hover { background:#e7f1ff; border-color:#6b94d0; }
QPushButton:pressed { background:#d6e6ff; border-color:#426bc5; }
QPushButton:focus { border:2px solid #426bc5; padding:6px 11px; }
QPushButton:disabled {
 background:#e2e8f1; color:#627386; border:1px solid #cbd5e0;
}
QPushButton#connectServer:enabled, QPushButton#enrollDevice:enabled,
QPushButton#prepareKakao:enabled, QPushButton#inputDraft:enabled {
 background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #386ec9,stop:1 #315aaf);
 color:white; border:1px solid #2f55a5;
}
QPushButton#connectServer:hover, QPushButton#enrollDevice:hover,
QPushButton#prepareKakao:hover, QPushButton#inputDraft:hover { background:#244eaa; color:white; }
QPushButton#sendMessage:enabled {
 background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #fff2a0,stop:1 #f6cb47);
 color:#43320a; border:1px solid #d6af31; font-weight:700; padding:7px 20px;
}
QPushButton#sendMessage:hover { background:#f5c43c; color:#382a09; }
QListWidget {
 background:rgba(244,249,255,192); border:1px solid #c8d8e9; border-radius:10px;
 padding:3px; outline:none; font-size:13px;
}
QListWidget::item {
 color:#1a395a; background:rgba(255,255,255,174);
 border:1px solid rgba(190,209,230,100); border-radius:8px;
 margin:3px 2px; padding:9px 7px; min-height:21px;
}
QListWidget::item:hover { background:#e4efff; border:1px solid #a3bfe8; }
QListWidget::item:selected { background:#3865b6; color:white; border:1px solid #2e569b; }
QListWidget:disabled { background:#e8edf4; }
QListWidget::item:disabled { color:#60758a; background:#eff2f7; }
QWidget#outgoingBubble {
 background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #fff7c2,stop:1 #ffdf7a);
 border:1px solid #e9c968; border-radius:13px;
}
QWidget#incomingBubble { background:rgba(255,255,255,232); border:1px solid #c9dbe9; border-radius:13px; }
QWidget#unknownBubble { background:#e5ecf5; border:1px solid #c2d0de; border-radius:13px; }
QLabel#bubbleBody { color:#172e49; font-size:14px; }
QLabel#bubbleTimestamp, QLabel[role="bubbleMeta"] { font-size:11px; color:#4b6176; }
QLabel#draftStatus {
 background:rgba(237,245,255,210); color:#314f6e; padding:7px;
 border:1px solid #c5d9ed; border-radius:9px; font-size:12px;
}
QLabel#connectionStatus {
 background:rgba(255,255,255,185); color:#25486a; padding:9px;
 border:1px solid #ccdcec; border-radius:11px; font-size:12px;
}
QProgressBar#activityProgress { border:none; background:#d4e2f6; border-radius:3px; min-height:5px; max-height:5px; }
QProgressBar#activityProgress::chunk { background:#3d6bc7; border-radius:3px; }
QSplitter::handle { background:transparent; }
QSplitter::handle:hover { background:#a9c5ec; border-radius:3px; }
QScrollBar:vertical { background:transparent; width:10px; margin:2px; }
QScrollBar::handle:vertical { background:#9bb4d1; border-radius:4px; min-height:28px; }
QScrollBar::handle:vertical:hover { background:#6f91bd; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background:none; }
QMessageBox { background:#f2f7fd; }
)QSS");
}
QPushButton *button(const QString &label,const char *name,QWidget *parent) {
    auto *b=new QPushButton(label,parent); b->setObjectName(QString::fromLatin1(name)); b->setMinimumHeight(32); return b;
}
QLabel *plainLabel(const QString &text,QWidget *parent=nullptr) {
    auto *l=new QLabel(text,parent); l->setTextFormat(Qt::PlainText); l->setWordWrap(true);return l;
}
// A literal repeated UIA Name is display-only; match the server's bounded text
// contract without reconstructing message text or accepting control characters.
bool validRawParentName(const QString &value){
    if(value.isEmpty()||value.size()>4096||value.trimmed().isEmpty())return false;
    int count=0;
    for(qsizetype i=0;i<value.size();++i){
        char32_t cp=value.at(i).unicode();
        if(QChar::isHighSurrogate(cp)){
            if(i+1>=value.size()||!value.at(i+1).isLowSurrogate())return false;
            const auto high=value.at(i);
            cp=QChar::surrogateToUcs4(high,value.at(++i));
        }else if(QChar::isLowSurrogate(cp))return false;
        if(++count>2048)return false;
        if(cp!=U'\r'&&cp!=U'\n'&&cp!=U'\t'&&(cp<32||(cp>=127&&cp<=159)))return false;
    }
    return true;
}
QString makeId() {return QUuid::createUuid().toString(QUuid::WithoutBraces);}
bool roomReceiptId(const QString &value){
    static const QRegularExpression id(QStringLiteral("^[A-Za-z0-9_-]{20,80}$"));
    return id.match(value).hasMatch();
}
bool validRoomKind(const QString &value){return value=="unknown"||value=="one_to_one"||value=="group"||value=="self";}
bool compositeRecentLabel(const QString &name,const QString &label){
    if(!validRawParentName(label))return false;
    for(const auto &prefix:QStringList{QStringLiteral("나와의 채팅, "),QStringLiteral("오픈채팅, "),QString()}){
        const QString start=prefix+name+QStringLiteral(", ");
        if(!label.startsWith(start))continue;
        auto remainder=label.mid(start.size());
        if(prefix==QStringLiteral("오픈채팅, ")){
            const qsizetype sep=remainder.indexOf(QStringLiteral(", "));
            if(sep<0)return false;
            remainder=remainder.mid(sep+2);
        }
        const QString trimChars=QStringLiteral(" ,\r\n\t");
        while(!remainder.isEmpty()&&trimChars.contains(remainder.front()))remainder.remove(0,1);
        while(!remainder.isEmpty()&&trimChars.contains(remainder.back()))remainder.chop(1);
        if(remainder.isEmpty())return false;
        if(remainder.endsWith(QStringLiteral("명"))){
            const auto digits=remainder.chopped(1).toUcs4();
            bool decimal=!digits.isEmpty();
            for(const auto cp:digits)if(QChar::category(cp)!=QChar::Number_DecimalDigit){decimal=false;break;}
            if(decimal)return false;
        }
        return true;
    }
    return false;
}
bool recentRevalidationReceipt(const QJsonObject &receipt){
    return !receipt.contains("recent_revalidate")||receipt.value("recent_revalidate")==true;
}
bool hasWriteEvidence(const QJsonObject &receipt){
    return receipt.contains("write_evidence")||receipt.contains("bound_kind");
}
bool validExactRecentEvidence(const QJsonObject &receipt,const QString &id,const QString &storedKind,bool reactivated=false){
    const auto actual=receipt.value("room_kind").toString(),bound=receipt.value("bound_kind").toString();
    return (receipt.value("write_evidence")=="exact_recent_row"||(reactivated&&receipt.value("write_evidence")=="exact_search_row"))&&receipt.value("favorite_id")==id&&
        roomReceiptId(id)&&validRoomKind(storedKind)&&validRoomKind(bound)&&validRoomKind(actual)&&
        !receipt.contains("room_access")&&(storedKind=="unknown"||storedKind==bound)&&
        (actual==bound||(reactivated&&actual=="unknown"));
}

bool validRoomTitle(const QString &value){
    if(value.isEmpty()||value.toUcs4().size()>120||value.trimmed()!=value)return false;
    for(const auto cp:value.toUcs4()){
        const auto cat=QChar::category(cp);
        if(cp!=0x200d&&(cat==QChar::Other_Control||cat==QChar::Other_Format||cat==QChar::Other_Surrogate||
            cat==QChar::Other_PrivateUse||cat==QChar::Other_NotAssigned||cat==QChar::Separator_Line||
            cat==QChar::Separator_Paragraph||(cat==QChar::Separator_Space&&cp!=' ')))return false;
    }
    return true;
}
bool validFavoriteRow(const QJsonObject &row){
    const auto id=row.value("id").toString();
    return roomReceiptId(id)&&row.value("favorite_id").toString()==id&&row.value("favorite")==true&&
        validRoomTitle(row.value("name").toString())&&validRoomKind(row.value("kind").toString());
}
QString favoriteFailureMessage(const QJsonObject &receipt){
    const auto stage=receipt.value("stage").toString();
    const auto reason=receipt.value("reason").toString();
    const QHash<QString,QString> steps{
        {"search",QObject::tr("검색")},{"search_recheck",QObject::tr("검색 후보 재검증")},
        {"open",QObject::tr("채팅방 열기")},{"clear_search",QObject::tr("검색어 정리")},
        {"refresh_tabs",QObject::tr("채팅 탭 갱신")},{"recent",QObject::tr("최근 목록 확인")},
        {"reactivate",QObject::tr("선택한 방 복귀")}};
    static const QRegularExpression safeReason(QStringLiteral("^[a-z][a-z0-9_]{0,79}$"));
    const auto detail=steps.value(stage,QObject::tr("단계 미확인"));
    return QObject::tr("즐겨찾기 열기 중단 · %1").arg(detail)+
        (safeReason.match(reason).hasMatch()?QStringLiteral(" (")+reason+QStringLiteral(")"):QString())+
        QObject::tr(". 이전 목록을 유지합니다. 화면 연결에서 실제 상태를 확인해 주세요. 자동 재시도하지 않습니다.");
}
bool validFavoriteRecent(const QJsonObject &receipt,const QString &id,const QString &name,const QString &kind){
    if(receipt.value("state")!="recent"||receipt.value("list_state")!="read"||receipt.value("favorite_scope")!="shared"||
       !receipt.value("rooms").isArray()||!receipt.value("favorites").isArray())return false;
    const auto rows=receipt.value("rooms").toArray();
    if(rows.size()>5)return false;
    QSet<QString> rowIds,favoriteIds;
    int selected=0;
    for(const auto &value:receipt.value("favorites").toArray()){
        const auto row=value.toObject();const auto fid=row.value("id").toString();
        if(!validFavoriteRow(row)||!row.value("can_open").isBool()||favoriteIds.contains(fid))return false;
        favoriteIds.insert(fid);
        if(fid==id){
            if(row.value("name").toString()!=name||row.value("kind").toString()!=kind)return false;
            ++selected;
        }
    }
    for(const auto &value:rows){
        const auto row=value.toObject();const auto rid=row.value("id").toString();
        if(!roomReceiptId(rid)||rowIds.contains(rid)||!validRoomTitle(row.value("name").toString())||
           !row.value("label").isString()||!row.value("can_open").isBool())return false;
        rowIds.insert(rid);
        if(row.contains("favorite_id")){
            const auto fid=row.value("favorite_id").toString();
            if(!favoriteIds.contains(fid)||(fid==id&&row.value("name").toString()!=name))return false;
        }
    }
    return selected==1;
}

bool validInitialRecent(const QJsonObject &receipt){
    if(receipt.value("state")!="recent"||receipt.value("list_state")!="read"||receipt.value("favorite_scope")!="shared"||
       !receipt.value("rooms").isArray()||!receipt.value("favorites").isArray())return false;
    const auto rows=receipt.value("rooms").toArray();
    if(rows.size()>5)return false;
    QHash<QString,QString> favoriteNames;
    QSet<QString> rowIds;
    for(const auto &value:receipt.value("favorites").toArray()){
        const auto row=value.toObject();const auto id=row.value("id").toString();
        if(!validFavoriteRow(row)||row.value("label")!=row.value("name")||!row.value("can_open").isBool()||favoriteNames.contains(id))return false;
        favoriteNames.insert(id,row.value("name").toString());
    }
    for(const auto &value:rows){
        const auto row=value.toObject();const auto id=row.value("id").toString(),name=row.value("name").toString(),label=row.value("label").toString();
        if(!roomReceiptId(id)||rowIds.contains(id)||!validRoomTitle(name)||label.isEmpty()||label.toUcs4().size()>4096||
           !row.value("can_open").isBool()||!row.value("favorite").isBool())return false;
        rowIds.insert(id);
        if(row.value("favorite")==true){
            const auto fid=row.value("favorite_id").toString();
            if(!favoriteNames.contains(fid)||favoriteNames.value(fid)!=name)return false;
        }else if(row.contains("favorite_id"))return false;
    }
    return true;
}

// Match the server's scalar limit and printable-character contract. LF
// represents a message line break; only an actual CRLF pair is normalized.
bool normalizeMessage(const QString &text,QString *normalized,bool requireBody=true){
    QString result=text;
    result.replace(QStringLiteral("\r\n"),QStringLiteral("\n"));
    int count=0;bool content=false;
    for(qsizetype i=0;i<result.size();++i){
        char32_t cp=result.at(i).unicode();
        if(QChar::isHighSurrogate(cp)){
            if(i+1>=result.size()||!result.at(i+1).isLowSurrogate())return false;
            const QChar high=result.at(i);
            cp=QChar::surrogateToUcs4(high,result.at(++i));
        }else if(QChar::isLowSurrogate(cp))return false;
        if(++count>512)return false;
        if(cp==U'\n'||cp==U' ')continue;
        // Python str.isprintable() rejects Other and Separator categories except
        // ASCII space. ZWJ is explicitly permitted for joined emoji.
        if(cp!=0x200d){
            const auto category=QChar::category(cp);
            if(category==QChar::Other_Control||category==QChar::Other_Format||
               category==QChar::Other_Surrogate||category==QChar::Other_PrivateUse||
               category==QChar::Other_NotAssigned||category==QChar::Separator_Space||
               category==QChar::Separator_Line||category==QChar::Separator_Paragraph)return false;
        }
        content=true;
    }
    if(requireBody&&!content)return false;
    if(normalized)*normalized=std::move(result);
    return true;
}
bool validMessage(const QString &text){return normalizeMessage(text,nullptr);}
// QTextDocument::toPlainText may convert NBSP and Unicode paragraph/line
// separators. Read the actual blocks so non-LF controls cannot be disguised
// and trailing blank lines remain exact.
QString composerText(const QPlainTextEdit *edit){
    QString result;
    for(auto block=edit->document()->firstBlock();block.isValid();block=block.next()){
        if(block!=edit->document()->firstBlock())result+=QChar(u'\n');
        result+=block.text();
    }
    return result;
}
class MessageComposer final : public QPlainTextEdit {
public:
    explicit MessageComposer(QWidget *parent,std::function<void()> rejected)
        :QPlainTextEdit(parent),rejected_(std::move(rejected)){
        setTabChangesFocus(true);
    }
protected:
    void insertFromMimeData(const QMimeData *source) override {
        if(!isEnabled()||isReadOnly()||!source||!source->hasText())return;
        QString normalized;
        // Inspect raw clipboard/drop text before Qt can silently turn CR or
        // paragraph separators into newline.
        if(!normalizeMessage(source->text(),&normalized,false)){rejected_();return;}
        insertPlainText(normalized);
    }
    void inputMethodEvent(QInputMethodEvent *event) override {
        if(!isEnabled()||isReadOnly()){event->ignore();return;}
        QString normalized;
        if(!normalizeMessage(event->commitString(),&normalized,false)){event->ignore();rejected_();return;}
        QInputMethodEvent adjusted(event->preeditString(),event->attributes());
        adjusted.setCommitString(normalized,event->replacementStart(),event->replacementLength());
        QPlainTextEdit::inputMethodEvent(&adjusted);
    }
    void keyPressEvent(QKeyEvent *event) override {
        if(event->key()==Qt::Key_Return||event->key()==Qt::Key_Enter){
            if(isEnabled()&&!isReadOnly())insertPlainText(QStringLiteral("\n"));
            event->accept();return;
        }
        QPlainTextEdit::keyPressEvent(event);
    }
private:
    std::function<void()> rejected_;
};
QString pendingKey(const QString &server) {
    return QStringLiteral("pending/")+QString::fromLatin1(QCryptographicHash::hash(server.toUtf8(),QCryptographicHash::Sha256).toHex());
}
QString safeCode(const ApiResult &r) {
    static const QRegularExpression valid(QStringLiteral("^[a-z][a-z0-9_]{0,79}$"));
    return valid.match(r.errorCode).hasMatch()?r.errorCode:QStringLiteral("network_or_response_error");
}
}
MainWindow::MainWindow(ApiClient *api,QWidget *parent):QMainWindow(parent),api_(api) {
    setWindowTitle(tr("카카오톡 서버 채팅"));setMinimumSize(760,690);resize(1240,860);
    auto *central=new GlassCanvas(this);setCentralWidget(central);setStyleSheet(glassStyle());
    auto *root=new QVBoxLayout(central);root->setContentsMargins(18,14,18,14);root->setSpacing(10);
    auto *headerPanel=new QFrame(central);headerPanel->setObjectName("headerPanel");
    auto *brandLayout=new QHBoxLayout(headerPanel);brandLayout->setContentsMargins(2,2,2,2);brandLayout->setSpacing(12);
    auto *brand=plainLabel(QStringLiteral("K"),headerPanel);brand->setObjectName("brandMark");brand->setFixedSize(48,48);brand->setAlignment(Qt::AlignCenter);brandLayout->addWidget(brand);
    auto *titles=new QVBoxLayout;titles->setSpacing(2);
    auto *heading=plainLabel(tr("카카오톡 서버 채팅"),headerPanel);heading->setObjectName("appTitle");titles->addWidget(heading);
    auto *subtitle=plainLabel(tr("등록 기기 전용 · UIA 검증 메시지"),headerPanel);subtitle->setObjectName("appSubtitle");titles->addWidget(subtitle);
    brandLayout->addLayout(titles,1);settingsToggle_=button(tr("연결 설정 접기"),"toggleConnectionSettings",headerPanel);brandLayout->addWidget(settingsToggle_);root->addWidget(headerPanel);
    quickBar_=new QWidget(central);quickBar_->setObjectName("quickBar");quickButtons_=new QHBoxLayout(quickBar_);quickButtons_->setContentsMargins(10,7,10,7);quickButtons_->setSpacing(7);quickStatus_=plainLabel(tr("연결 설정"),quickBar_);quickButtons_->addWidget(quickStatus_,1);quickBar_->hide();root->addWidget(quickBar_);
    auto *authScroll=new QScrollArea(central);authScroll_=authScroll;authScroll->setObjectName("authScroll");authScroll->setWidgetResizable(true);authScroll->setFrameShape(QFrame::NoFrame);authScroll->setHorizontalScrollBarPolicy(Qt::ScrollBarAlwaysOff);
    authScroll->viewport()->setAutoFillBackground(false);
    auto *authContainer=new QWidget(authScroll);authContainer->setObjectName("authCards");
    authCards_=new QBoxLayout(QBoxLayout::LeftToRight,authContainer);authCards_->setContentsMargins(0,0,0,0);authCards_->setSpacing(10);
    authScroll->setWidget(authContainer);authScroll->setMinimumHeight(230);authScroll->setMaximumHeight(260);root->addWidget(authScroll);

    auto *serverGroup=new QGroupBox(tr("01  서버 연결"),authContainer);auto *serverForm=new QFormLayout(serverGroup);serverForm->setContentsMargins(12,8,12,10);serverForm->setHorizontalSpacing(8);serverForm->setVerticalSpacing(5);serverForm->setFieldGrowthPolicy(QFormLayout::AllNonFixedFieldsGrow);serverForm->setRowWrapPolicy(QFormLayout::WrapLongRows);
    server_=new QLineEdit(QStringLiteral("https://api.bluewaikiki.top/kakao_talk"),serverGroup);server_->setObjectName("serverUrl");server_->setMinimumHeight(32);
    deviceCode_=new QLineEdit(serverGroup);deviceCode_->setObjectName("deviceCode");deviceCode_->setEchoMode(QLineEdit::Password);deviceCode_->setMaxLength(128);deviceCode_->setMinimumHeight(32);
    enroll_=button(tr("기기 등록"),"enrollDevice",serverGroup);
    serverForm->addRow(tr("HTTPS API"),server_);serverForm->addRow(tr("일회용 등록 코드"),deviceCode_);serverForm->addRow(enroll_);deviceStatus_=plainLabel(tr("기기 등록 필요"),serverGroup);deviceStatus_->setObjectName("deviceStatus");serverForm->addRow(deviceStatus_);
    auto *serverButtons=new QGridLayout;serverButtons_=serverButtons;serverButtons->setHorizontalSpacing(5);serverButtons->setVerticalSpacing(5);registerDevice_=button(tr("기기 등록 안내"),"registerDevice",serverGroup);connect_=button(tr("서버 연결"),"connectServer",serverGroup);disconnect_=button(tr("연결 해제"),"disconnectServer",serverGroup);
    forgetDevice_=button(tr("로컬 등록 해제"),"forgetDevice",serverGroup);serverButtons->addWidget(registerDevice_,0,0);serverButtons->addWidget(forgetDevice_,0,1);serverButtons->addWidget(connect_,1,0);serverButtons->addWidget(disconnect_,1,1);serverForm->addRow(serverButtons);
    serverForm->addRow(plainLabel(tr("서버 터미널에서 관리자가 발급한 일회용 코드를 입력해 기기를 등록하세요. 개발자 화면 인증은 필요하지 않습니다."),serverGroup));authCards_->addWidget(serverGroup,1);
    auto *loginGroup=new QGroupBox(tr("02  카카오톡 설치 및 로그인"),authContainer);auto *loginForm=new QFormLayout(loginGroup);loginForm->setContentsMargins(12,8,12,10);loginForm->setHorizontalSpacing(8);loginForm->setVerticalSpacing(5);loginForm->setFieldGrowthPolicy(QFormLayout::AllNonFixedFieldsGrow);loginForm->setRowWrapPolicy(QFormLayout::WrapLongRows);
    installation_=plainLabel(tr("서버 연결 후 설치 상태를 확인합니다."),loginGroup);installation_->setObjectName("installationStatus");
    loginForm->addRow(installation_);
    loginGuidance_=plainLabel(tr("카카오톡 계정 로그인과 모바일 인증은 웹 화면 연결에서 직접 진행하세요. 이 앱은 계정 아이디와 비밀번호를 받지 않습니다."),loginGroup);
    loginGuidance_->setObjectName("webLoginGuidance");loginForm->addRow(loginGuidance_);
    auto *loginButtons=new QGridLayout;loginButtons_=loginButtons;loginButtons->setHorizontalSpacing(5);loginButtons->setVerticalSpacing(5);
    refreshInstall_=button(tr("설치 상태 조회"),"refreshInstallation",loginGroup);
    prepare_=button(tr("카카오톡 준비"),"prepareKakao",loginGroup);
    openLoginWeb_=button(tr("웹 화면 연결 열기"),"openLoginWeb",loginGroup);
    kakaoLogout_=button(tr("카카오톡 로그아웃 (UIA 미검증)"),"kakaoLogout",loginGroup);kakaoLogout_->setEnabled(false);kakaoLogout_->setToolTip(tr("실제 카카오톡 계정 로그아웃 동작은 아직 확인하지 못해 비활성화했습니다."));
    cancelPrepare_=button(tr("준비 상태 확인 취소"),"cancelPrepare",loginGroup);
    loginButtons->addWidget(refreshInstall_,0,0);loginButtons->addWidget(prepare_,0,1);loginButtons->addWidget(openLoginWeb_,1,0,1,2);
    loginButtons->addWidget(cancelPrepare_,2,0,1,2);loginButtons->addWidget(kakaoLogout_,2,0,1,2);loginForm->addRow(loginButtons);authCards_->addWidget(loginGroup,1);
    auto *split=new QSplitter(Qt::Horizontal,central);split->setChildrenCollapsible(false);split->setHandleWidth(9);root->addWidget(split,1);
    auto *sidebar=new QWidget(split);sidebar->setObjectName("roomPanel");sidebar->setMinimumWidth(195);auto *side=new QVBoxLayout(sidebar);side->setContentsMargins(12,12,12,12);side->setSpacing(7);
    refreshRooms_=button(tr("목록 새로고침"),"refreshRooms",sidebar);side->addWidget(refreshRooms_);
    recentListStatus_=plainLabel(tr("목록 새로고침을 눌러 주세요."),sidebar);recentListStatus_->setObjectName("recentListStatus");side->addWidget(recentListStatus_);
    auto *favoritesTitle=plainLabel(tr("즐겨찾기 · 등록 기기 공유"),sidebar);favoritesTitle->setProperty("role","section");side->addWidget(favoritesTitle);
    favorites_=new QListWidget(sidebar);favorites_->setObjectName("favoriteRooms");side->addWidget(favorites_,1);
    auto *recentTitle=plainLabel(tr("최근 채팅 · 최대 5개"),sidebar);recentTitle->setProperty("role","section");side->addWidget(recentTitle);
    recent_=new QListWidget(sidebar);recent_->setObjectName("recentRooms");
    // Keep recent rows inside their own fixed-height scrolling viewport.
    // Requesting five verified rows must not expand the overall chat window.
    recent_->setSizeAdjustPolicy(QAbstractScrollArea::AdjustIgnored);
    recent_->setVerticalScrollMode(QAbstractItemView::ScrollPerPixel);
    recent_->setVerticalScrollBarPolicy(Qt::ScrollBarAsNeeded);
    recent_->setHorizontalScrollBarPolicy(Qt::ScrollBarAlwaysOff);
    recent_->setMaximumHeight(230);side->addWidget(recent_,2);
    favorite_=button(tr("선택한 항목 즐겨찾기 변경"),"toggleFavorite",sidebar);side->addWidget(favorite_);
    rebind_=button(tr("즐겨찾기 재연결"),"rebindFavorite",sidebar);side->addWidget(rebind_);
    auto *chat=new QWidget(split);chat->setObjectName("chatPanel");chat->setMinimumWidth(380);auto *chatLayout=new QVBoxLayout(chat);chatLayout->setContentsMargins(14,12,14,12);chatLayout->setSpacing(9);
    auto *header=new QHBoxLayout;roomTitle_=plainLabel(tr("채팅방을 선택해 주세요."),chat);roomTitle_->setObjectName("roomTitle");header->addWidget(roomTitle_,1);
    refreshMessages_=button(tr("대화 새로고침"),"refreshMessages",chat);header->addWidget(refreshMessages_);bindSearch_=button(tr("작성 연결"),"bindFavoriteSearch",chat);header->addWidget(bindSearch_);chatLayout->addLayout(header);
    favoriteChoicePanel_=new QWidget(chat);favoriteChoicePanel_->setObjectName("favoriteChoicePanel");
    auto *choiceLayout=new QVBoxLayout(favoriteChoicePanel_);choiceLayout->setContentsMargins(6,6,6,6);
    favoriteChoiceText_=plainLabel(QString(),favoriteChoicePanel_);favoriteChoiceText_->setObjectName("favoriteChoiceText");choiceLayout->addWidget(favoriteChoiceText_);
    auto *choiceButtons=new QHBoxLayout;
    favoriteChoiceYes_=button(tr("확인"),"favoriteChoiceConfirm",favoriteChoicePanel_);
    favoriteChoiceNo_=button(tr("취소"),"favoriteChoiceCancel",favoriteChoicePanel_);
    favoriteChoiceDismiss_=button(tr("취소"),"favoriteChoiceDismiss",favoriteChoicePanel_);favoriteChoiceDismiss_->hide();
    for(auto *choice:{favoriteChoiceYes_,favoriteChoiceNo_,favoriteChoiceDismiss_}){choice->setAutoDefault(false);choice->setDefault(false);choiceButtons->addWidget(choice);}
    choiceLayout->addLayout(choiceButtons);chatLayout->addWidget(favoriteChoicePanel_);favoriteChoicePanel_->hide();
    favoriteChoiceTimer_=new QTimer(this);favoriteChoiceTimer_->setObjectName("favoriteChoiceTimer");favoriteChoiceTimer_->setSingleShot(true);
    connect(favoriteChoiceTimer_,&QTimer::timeout,this,[this]{if(favoriteChoice_){finishFavorite(tr("확인 시간이 지났습니다. 화면 연결에서 상태를 확인한 뒤 다시 선택하세요."));updateControls();}});
    connect(favoriteChoiceYes_,&QPushButton::clicked,this,[this]{chooseFavoriteAction(true);});
    connect(favoriteChoiceNo_,&QPushButton::clicked,this,[this]{chooseFavoriteAction(false);});
    connect(favoriteChoiceDismiss_,&QPushButton::clicked,this,[this]{
        if(!favoriteChoice_||!favoriteChoiceDismiss_->isVisible())return;
        if(!connected_||!accountLoggedIn_||api_->authGeneration()!=favoriteAuthGeneration_||favoriteChoiceDeadline_.hasExpired())
            finishFavorite(tr("서버 연결 또는 확인 상태가 변경되었습니다."));
        else {clearFavoriteChoice();favoriteFlow_=false;status(tr("최근 채팅 선택을 취소했습니다."));}
        updateControls();
    });

    scroll_=new QScrollArea(chat);scroll_->setObjectName("messageScroll");scroll_->setWidgetResizable(true);scroll_->setFrameShape(QFrame::NoFrame);scroll_->setHorizontalScrollBarPolicy(Qt::ScrollBarAlwaysOff);scroll_->viewport()->setAutoFillBackground(false);
    auto *contents=new QWidget(scroll_);contents->setObjectName("messages");messages_=new QVBoxLayout(contents);messages_->setAlignment(Qt::AlignTop);messages_->setSpacing(11);messages_->setContentsMargins(4,5,4,5);scroll_->setWidget(contents);chatLayout->addWidget(scroll_,1);
    draftStatus_=plainLabel(tr("먼저 메시지를 입력하고 서버 작성란 확인 후 전송하세요."),chat);draftStatus_->setObjectName("draftStatus");chatLayout->addWidget(draftStatus_);
    compose_=new MessageComposer(chat,[this]{draftStatus_->setText(tr("붙여넣기/입력에 허용하지 않는 제어문자, 문자 또는 512자 초과가 있어 적용하지 않았습니다."));});compose_->setObjectName("composeMessage");compose_->setPlaceholderText(tr("메시지 작성 (Enter 줄바꿈 · 최대 512자)"));compose_->setMinimumHeight(50);compose_->setMaximumHeight(126);chatLayout->addWidget(compose_);
    auto *actions=new QGridLayout;actions->setHorizontalSpacing(6);actions->setVerticalSpacing(5);pending_=button(tr("전송 결과 확인"),"checkPending",chat);input_=button(tr("작성란 입력 확인"),"inputDraft",chat);send_=button(tr("전송"),"sendMessage",chat);resolve_=button(tr("카카오톡에서 직접 확인 완료"),"resolveDraft",chat);actions->addWidget(pending_,0,0);actions->addWidget(resolve_,0,1);actions->addWidget(input_,1,0);actions->addWidget(send_,1,1);chatLayout->addLayout(actions);
    split->setStretchFactor(0,0);split->setStretchFactor(1,1);split->setSizes({275,900});
    status_=plainLabel(tr("연결 대기"),central);status_->setObjectName("connectionStatus");root->addWidget(status_);activity_=new QProgressBar(central);activity_->setObjectName("activityProgress");activity_->setRange(0,0);activity_->setTextVisible(false);activity_->setAccessibleName(tr("서버 작업 진행 중"));activity_->hide();root->addWidget(activity_);
    connect(settingsToggle_,&QPushButton::clicked,this,[this]{setAuthCollapsed(!authCollapsed_);updateControls();});
    connect(registerDevice_,&QPushButton::clicked,this,[this]{
        QMessageBox::information(this,tr("서버 기기 등록"),tr("서버 터미널에서 관리자가 발급한 일회용 코드를 입력하세요. 기기 등록 후 서버 연결을 누르면 일반 채팅 기능을 사용할 수 있습니다."));
    });
    connect(forgetDevice_,&QPushButton::clicked,this,[this]{
        if(connected_||busy_||!api_->hasDeviceToken())return;
        if(QMessageBox::question(this,tr("로컬 등록 해제"),tr("앱의 로컬 인증을 지웁니다. 서버에서 발급한 기기 권한 취소는 서버 터미널에서 관리자가 별도로 진행해야 합니다. 계속할까요?"))!=QMessageBox::Yes)return;
        api_->reset();deviceCode_->clear();status(tr("로컬 등록 해제 완료. 새 등록 코드를 입력하세요."));updateControls();
    });
    connect(enroll_,&QPushButton::clicked,this,&MainWindow::enrollDevice);
    connect(connect_,&QPushButton::clicked,this,&MainWindow::connectServer);
    connect(disconnect_,&QPushButton::clicked,this,&MainWindow::disconnectServer);
    connect(refreshInstall_,&QPushButton::clicked,this,&MainWindow::refreshInstallation);
    connect(prepare_,&QPushButton::clicked,this,&MainWindow::prepareKakao);
    connect(openLoginWeb_,&QPushButton::clicked,this,[]{QDesktopServices::openUrl(QUrl(QStringLiteral("https://app.bluewaikiki.top/kakao_talk/")));});
    connect(cancelPrepare_,&QPushButton::clicked,this,[this]{clearPrepareFlow();installationTimer_->stop();status(tr("상태 확인을 취소했습니다. 진행 중인 설치는 서버에서 계속될 수 있습니다."));updateControls();});
    connect(refreshRooms_,&QPushButton::clicked,this,&MainWindow::refreshRooms);
    connect(recent_,&QListWidget::itemClicked,this,[this](QListWidgetItem *item){favorites_->clearSelection();chooseRoom(item);updateControls();});
    connect(favorites_,&QListWidget::itemClicked,this,[this](QListWidgetItem *item){recent_->clearSelection();openFavorite(item);updateControls();});
    connect(favorite_,&QPushButton::clicked,this,&MainWindow::toggleFavorite);
    connect(rebind_,&QPushButton::clicked,this,&MainWindow::rebindFavorite);
    connect(refreshMessages_,&QPushButton::clicked,this,&MainWindow::readRoom);
    connect(bindSearch_,&QPushButton::clicked,this,&MainWindow::bindFavoriteSearch);
    connect(compose_,&QPlainTextEdit::textChanged,this,&MainWindow::updateControls);
    connect(input_,&QPushButton::clicked,this,&MainWindow::inputDraft);
    connect(send_,&QPushButton::clicked,this,&MainWindow::sendDraft);
    connect(pending_,&QPushButton::clicked,this,&MainWindow::checkPending);
    connect(resolve_,&QPushButton::clicked,this,[this]{
        if(!resolve_->isEnabled())return;
        const bool dispatched=!pendingId_.isEmpty()&&dispatchKnown_;
        const QString question=dispatched?tr("카카오톡에서 전송 실행 결과를 직접 확인했나요? 동일한 메시지를 다시 보내지 말고 다음 메시지를 새로 작성하세요."):tr("카카오톡 화면에서 작성란과 이전 작업을 직접 확인했나요? 서버의 기존 초안은 삭제하지 않습니다. 새 입력 시 서버가 빈 작성란을 다시 검증합니다.");
        if(QMessageBox::question(this,tr("직접 확인"),question)!=QMessageBox::Yes)return;
        if(dispatched&&!rememberPending({})){status(tr("전송 기록 정리 실패. 계속 차단합니다."));return;}
        dispatchKnown_=false;resetRoom();status(tr("직접 확인 기록 완료. 최근 채팅 목록을 다시 조회하세요."));updateControls();
    });
    installationTimer_=new QTimer(this);installationTimer_->setInterval(3000);
    prepareDeadline_=new QTimer(this);prepareDeadline_->setSingleShot(true);prepareDeadline_->setInterval(600000);
    connect(prepareDeadline_,&QTimer::timeout,this,[this]{clearPrepareFlow();installationTimer_->stop();status(tr("준비 상태 확인 시간이 끝났습니다. 설치 상태를 다시 조회하세요."));updateControls();});
    connect(installationTimer_,&QTimer::timeout,this,[this]{if(connected_&&!busy_)refreshInstallation();});
    const QUrl defaultUrl(server_->text());
    apiBase_=defaultUrl.adjusted(QUrl::StripTrailingSlash).toString(QUrl::FullyEncoded);
    api_->setBaseUrl(defaultUrl);
    if(api_->restoreDeviceToken())status(tr("저장된 기기 등록 정보를 불러왔습니다. 서버 연결을 누르세요."));
    updateControls();
}
MainWindow::~MainWindow(){clearPrepareFlow();}
void MainWindow::resizeEvent(QResizeEvent *event){
    QMainWindow::resizeEvent(event);
    if(authCards_)authCards_->setDirection(event->size().width()<980?QBoxLayout::TopToBottom:QBoxLayout::LeftToRight);
}
void MainWindow::setAuthCollapsed(bool collapsed){
    if(!authScroll_||!quickBar_||authCollapsed_==collapsed)return;
    authCollapsed_=collapsed;
    if(collapsed){
        quickButtons_->addWidget(refreshInstall_);
        quickButtons_->addWidget(disconnect_);
        quickButtons_->addWidget(kakaoLogout_);
        authScroll_->hide();quickBar_->show();
    }else{
        loginButtons_->addWidget(refreshInstall_,0,0);
        serverButtons_->addWidget(disconnect_,1,1);
        loginButtons_->addWidget(kakaoLogout_,1,0,1,2);
        quickBar_->hide();authScroll_->show();
    }
    refreshInstall_->show();disconnect_->show();kakaoLogout_->setVisible(accountLoggedIn_);
    settingsToggle_->setText(collapsed?tr("연결 설정 열기"):tr("연결 설정 접기"));
}
void MainWindow::status(const QString &message){status_->setText(message);}
void MainWindow::request(const QString &method,const QString &path,const QJsonObject &body,Done done){
    if(busy_)return;busy_=true;updateControls();
    QPointer<MainWindow> self(this);
    api_->request(method,path,body,[self,done=std::move(done)](ApiResult r){
        if(!self)return;self->busy_=false;
        done(r);if(self)self->updateControls();
    });
}
void MainWindow::fail(const ApiResult &r,const QString &context){
    const QString code=safeCode(r);
    if(prepareFlow_){clearPrepareFlow();installationTimer_->stop();}
    const QString explanation = code=="app_clear_chat_search"?tr("카카오톡 채팅 검색란을 비운 뒤 다시 조회하세요."):code=="app_recent_unverified"?tr("최근 채팅 목록을 정확히 확인하지 못했습니다."):code=="app_device_grant_invalid"?tr("기기 등록이 만료되었거나 취소되었습니다. 새 코드를 발급받으세요."):QString();
    status(context+tr(" 실패: ")+code+(explanation.isEmpty()?QString():QStringLiteral(" · ")+explanation));
    if(r.status==401 && !connected_ && code.startsWith("app_device_")){api_->reset();}
    if(r.status==401 && connected_){
        connected_=false;if(code.startsWith("viewer_")||code.startsWith("app_session_")||code.startsWith("app_viewer_"))api_->setViewerToken({});else api_->reset();installationTimer_->stop();
        resetRoom();clearRoomLists();clientReady_=accountLoggedIn_=false;wineInstall_=kakaoInstall_=startAvailable_=false;
        status(tr("서버 인증이 만료되었습니다. 다시 연결하세요. 미확인 전송은 자동 재시도하지 않습니다."));
    }
}
void MainWindow::updateControls(){
    if(favoriteChoice_&&(!connected_||!accountLoggedIn_||!api_->hasDeviceToken()||!api_->hasViewerToken()||api_->authGeneration()!=favoriteAuthGeneration_||favoriteChoiceDeadline_.hasExpired()))
        finishFavorite(tr("서버 연결 또는 확인 상태가 변경되었습니다. 채팅방을 열지 않았습니다."));
    if(activity_)activity_->setVisible(busy_||prepareFlow_||(favoriteFlow_&&!favoriteChoice_));
    const bool active=connected_&&!busy_&&!favoriteFlow_;
    const bool protectedDraft=staged_||draftUncertain_||!pendingId_.isEmpty();
    const bool enrolled=api_->hasDeviceToken();
    if(!connected_&&authCollapsed_)setAuthCollapsed(false);
    settingsToggle_->setEnabled(connected_&&!busy_&&!favoriteFlow_);
    quickStatus_->setText(accountLoggedIn_?tr("등록 기기 연결 · 로그인 확인"):tr("등록 기기 연결 · 로그인 확인 필요"));
    server_->setEnabled(!connected_&&!busy_&&!enrolled);deviceCode_->setEnabled(!connected_&&!busy_&&!enrolled);
    enroll_->setEnabled(!connected_&&!busy_&&!enrolled);connect_->setEnabled(!connected_&&!busy_&&enrolled);
    deviceStatus_->setText(enrolled?(api_->devicePersisted()?tr("기기 등록됨 · 이 기기의 보안 저장소에 보존"):tr("기기 등록됨 · 이번 앱 실행 동안만 보존")):tr("기기 등록 필요"));
    disconnect_->setEnabled(active||(connected_&&!busy_&&bool(favoriteChoice_)));registerDevice_->setEnabled(!busy_);forgetDevice_->setEnabled(!connected_&&!busy_&&enrolled);
    refreshInstall_->setEnabled(active&&!protectedDraft);
    prepare_->setVisible(!accountLoggedIn_&&!clientReady_);
    prepare_->setEnabled(active&&!prepareFlow_&&!protectedDraft&&!clientReady_&&(wineInstall_||kakaoInstall_||startAvailable_));
    openLoginWeb_->setVisible(!accountLoggedIn_&&clientReady_);
    openLoginWeb_->setEnabled(active&&!protectedDraft&&!prepareFlow_);
    loginGuidance_->setVisible(!accountLoggedIn_);
    kakaoLogout_->setVisible(accountLoggedIn_);kakaoLogout_->setEnabled(false);
    cancelPrepare_->setVisible(prepareFlow_);cancelPrepare_->setEnabled(active&&prepareFlow_);
    const bool canRefresh=active&&!protectedDraft&&!prepareFlow_&&composerText(compose_).isEmpty();
    const bool roomNavigation=canRefresh&&roomsFresh_;
    refreshRooms_->setEnabled(canRefresh);
    recent_->setEnabled(canRefresh&&(roomsFresh_||recentRevalidate_));
    // A saved ID may request a fresh explicit search, never reuse an old room ticket.
    favorites_->setEnabled(accountLoggedIn_&&canRefresh&&!roomCleanupPending_);
    auto selected=recent_->selectedItems();if(selected.isEmpty())selected=favorites_->selectedItems();
    const auto selectedRow=selected.size()==1?selected.first()->data(Qt::UserRole).toJsonObject():QJsonObject();
    const bool canChange=!selectedRow.isEmpty()&&(selectedRow.value("favorite").toBool()||selectedRow.value("can_open").toBool());
    favorite_->setEnabled(roomNavigation&&canChange);
    favorite_->setText(selectedRow.value("favorite").toBool()?tr("즐겨찾기 제거"):tr("즐겨찾기 추가"));
    rebind_->setEnabled(roomNavigation&&!rebindCandidate().isEmpty());
    const bool bindEligible=roomReadOnly_&&roomReadVerified_&&!roomCleanupPending_&&!roomId_.isEmpty()&&
        roomReadAuthGeneration_==api_->authGeneration()&&accountLoggedIn_&&(roomsFresh_||roomReactivated_);
    bindSearch_->setVisible(bindEligible);bindSearch_->setEnabled(bindEligible&&canRefresh&&api_->hasDeviceToken()&&api_->hasViewerToken());
    refreshMessages_->setEnabled(active&&(roomsFresh_||roomCleanupPending_||roomReactivated_)&&!prepareFlow_&&!roomId_.isEmpty());
    compose_->setEnabled(!roomReadOnly_&&active&&(roomsFresh_||roomReactivated_)&&!prepareFlow_&&!roomId_.isEmpty()&&!protectedDraft);
    const auto text=composerText(compose_);
    input_->setEnabled(!roomReadOnly_&&active&&(roomsFresh_||roomReactivated_)&&!prepareFlow_&&!roomId_.isEmpty()&&!protectedDraft&&validMessage(text));
    QString normalized;const bool exactDraft=normalizeMessage(text,&normalized)&&normalized==verifiedDraft_;
    send_->setEnabled(!roomReadOnly_&&active&&(roomsFresh_||roomReactivated_)&&!roomId_.isEmpty()&&staged_&&!draftUncertain_&&pendingId_.isEmpty()&&exactDraft);
    pending_->setEnabled(active&&!pendingId_.isEmpty());
    resolve_->setEnabled(active&&draftUncertain_&&(pendingId_.isEmpty()||dispatchKnown_));
    if(roomReadOnly_)draftStatus_->setText(!roomSearchVerification_.isEmpty()?tr("읽기 전용 · ")+(roomSearchVerification_=="visible_only"?tr("표시된 검색 결과 확인 (전체 유일성 미확인)"):tr("전체 검색 결과 확인"))+(roomCleanupPending_?tr(" · 검색어/목록 정리 미완료"):QString()):roomCleanupPending_?tr("읽기 전용 · 검색어/목록 정리 미완료"):roomReactivated_?tr("읽기 전용 · 방 종류 또는 기존 방 연결 미확인"):tr("읽기 전용 · 방 종류 미확인"));
    else if(!protectedDraft&&!text.isEmpty()&&!validMessage(text))draftStatus_->setText(tr("최대 512자, 공백만 입력할 수 없으며 줄바꿈(LF) 외 제어문자는 사용할 수 없습니다."));
    else if(!protectedDraft&&!text.isEmpty())draftStatus_->setText(tr("먼저 메시지를 입력하고 서버 작성란 확인 후 전송하세요."));
}
void MainWindow::resetRoom(){clearFavoriteChoice();roomSearchVerification_.clear();roomReadVerified_=false;dispatchKnown_=false;roomId_.clear();roomReadOnly_=false;roomCleanupPending_=false;roomReactivated_=false;roomName_.clear();openedRowId_.clear();staged_=draftUncertain_=false;verifiedDraft_.clear();compose_->clear();clearMessages();roomTitle_->setText(tr("채팅방을 선택해 주세요."));draftStatus_->setText(tr("먼저 메시지를 입력하고 서버 작성란 확인 후 전송하세요."));}
void MainWindow::enrollDevice(){
    if(busy_||connected_||api_->hasDeviceToken())return;
    QUrl url(server_->text().trimmed());
    if(!url.isValid()||url.scheme()!=QStringLiteral("https")||url.host().isEmpty()||!url.userInfo().isEmpty()||url.hasQuery()||url.hasFragment()){status(tr("유효한 HTTPS 서버 주소를 입력하세요."));return;}
    if(deviceCode_->text().trimmed().isEmpty()){status(tr("일회용 등록 코드를 입력하세요."));return;}
    api_->setBaseUrl(url);apiBase_=url.adjusted(QUrl::StripTrailingSlash).toString(QUrl::FullyEncoded);
    const QJsonObject body{{"code",deviceCode_->text().trimmed()}};deviceCode_->clear();
    request("POST","/v1/desktop-app/enroll",body,[this](const ApiResult &r){
        const QString token=r.body.value("device_token").toString();
        if(!r.ok()||token.isEmpty()){fail(r,tr("기기 등록"));return;}
        api_->setDeviceToken(token.toUtf8());status(tr("기기 등록 완료. 서버 연결을 누르세요."));
    });
}
void MainWindow::connectServer(){
    if(busy_||connected_||!api_->hasDeviceToken())return;
    QUrl url(server_->text().trimmed());
    if(!url.isValid()||url.scheme()!=QStringLiteral("https")||url.host().isEmpty()||!url.userInfo().isEmpty()||url.hasQuery()||url.hasFragment()){
        status(tr("HTTPS 주소를 확인하세요. 아이디, 비밀번호, 쿼리를 URL에 넣지 마세요."));return;
    }
    QSettings settings;pendingId_=settings.value(pendingKey(apiBase_)).toString();
    if(!pendingId_.isEmpty() && (QUuid(pendingId_).isNull()||QUuid(pendingId_).toString(QUuid::WithoutBraces)!=pendingId_)){status(tr("이전 요청 기록이 손상되었습니다. 전송을 위해 서버 운영자 확인이 필요합니다."));return;}
    status(tr("서버 세션 확인 중…"));
    request("POST","/v1/desktop-app/session",{},[this](const ApiResult &r){
        const QString token=r.body.value("session_token").toString();
        if(!r.ok()||token.isEmpty()){fail(r,tr("서버 연결"));return;}
        api_->setViewerToken(token.toUtf8());connectionAuthGeneration_=api_->authGeneration();initialRecentAttempted_=false;initialBootstrapAvailable_=true;resetRoom();clearRoomLists();connected_=true;status(tr("등록 기기 서버 연결 완료. 저장된 즐겨찾기 확인 중…"));readInitialFavorites();
    });
}
void MainWindow::disconnectServer(){
    if(!connected_||busy_||(favoriteFlow_&&!favoriteChoice_))return;
    if(favoriteChoice_)finishFavorite(tr("즐겨찾기 확인을 종료했습니다."));
    if(staged_||draftUncertain_) if(QMessageBox::question(this,tr("연결 해제"),tr("서버 작성란에 미전송 내용이 남아 있을 수 있습니다. 자동 삭제하지 않습니다. 연결을 해제할까요?"))!=QMessageBox::Yes)return;
    clearPrepareFlow();
    installationTimer_->stop();
    request("POST","/v1/desktop-app/session/logout",{},[this](const ApiResult &){
        api_->setViewerToken({});connected_=clientReady_=accountLoggedIn_=wineInstall_=kakaoInstall_=startAvailable_=false;installationTimer_->stop();
        resetRoom();clearRoomLists();
        installation_->setText(tr("서버 연결 후 설치 상태를 확인합니다."));status(tr("앱 서버 연결 해제 · 카카오톡 계정 로그아웃은 하지 않았습니다. 미확인 전송 기록은 보존됩니다."));
    });
}
void MainWindow::refreshInstallation(){
    if(!connected_||busy_||favoriteFlow_||connectionAuthGeneration_!=api_->authGeneration()||!api_->hasDeviceToken()||!api_->hasViewerToken())return;
    const auto generation=connectionAuthGeneration_;
    const bool bootstrap=!initialRecentAttempted_&&initialBootstrapAvailable_&&!prepareFlow_&&roomId_.isEmpty()&&
        !staged_&&!draftUncertain_&&pendingId_.isEmpty()&&composerText(compose_).isEmpty();
    request(bootstrap?"POST":"GET","/v1/desktop-app/status",{},[this,generation,bootstrap](const ApiResult &r){
        if(!connected_||generation!=connectionAuthGeneration_)return;
        if(generation!=api_->authGeneration()){accountLoggedIn_=false;markRoomsStale();return;}
        if(bootstrap&&(r.status==404||r.status==405)){
            // Older server has GET status only. Do not dispatch any
            // automatic second request after failure. The next explicit
            // status check can safely use GET with legacy one-shot logic.
            initialBootstrapAvailable_=false;
        }
        if(!r.ok()){installationTimer_->stop();accountLoggedIn_=false;markRoomsStale();fail(r,tr("설치 상태 조회"));return;}
        const bool previouslyLoggedIn=accountLoggedIn_;
        auto data=r.body.value("installation").toObject();clientReady_=data.value("client_ready").toBool();accountLoggedIn_=clientReady_&&r.body.value("account_state").toString()=="logged_in";
        if(!accountLoggedIn_||r.body.value("client_window_state").toString()=="unknown")markRoomsStale();
        if(accountLoggedIn_){if(!previouslyLoggedIn)setAuthCollapsed(true);}else if(previouslyLoggedIn)setAuthCollapsed(false);wineInstall_=data.value("wine_install_available").toBool();kakaoInstall_=data.value("kakao_install_available").toBool();
        const auto stage=data.value("stage").toString(),process=r.body.value("client_process_state").toString();
        startAvailable_=data.value("package_installed").toBool()&&!clientReady_&&
            (process=="stopped" || (process.isEmpty() && (stage=="installed_client_stopped"||stage=="installed_launch_timed_out")));
        installation_->setText(data.value("label").toString(tr("설치 상태 미확인"))+ (clientReady_?(accountLoggedIn_?tr(" · 로그인 확인"):tr(" · 실행 확인 (로그인 미확인)")):QString()));
        if(prepareFlow_){
            if(accountLoggedIn_){clearPrepareFlow();installationTimer_->stop();status(tr("이미 로그인되어 있습니다. 최근 채팅 목록을 조회하세요."));
                if(r.body.value("client_window_state")!="unknown")maybeInitialRecent(r.body,bootstrap);return;}
            if(data.value("result").toString()=="failed"&&(wineRequested_||kakaoRequested_||startRequested_)){
                clearPrepareFlow();installationTimer_->stop();status(tr("설치 또는 실행 실패. 상태를 확인하고 다시 준비 요청하세요."));return;
            }
            advancePrepareFlow();return;
        }
        if(clientReady_||wineInstall_||kakaoInstall_||startAvailable_||data.value("result").toString()=="failed")installationTimer_->stop();
        else if(!installationTimer_->isActive())installationTimer_->start();
        if(accountLoggedIn_)status(tr("카카오톡 로그인 상태를 확인했어요. 최근 채팅 목록을 조회하세요."));
        else if(clientReady_)status(tr("카카오톡 실행 확인. 웹 화면 연결에서 직접 로그인 및 모바일 인증을 완료한 뒤 상태를 조회하세요."));
        else if(startAvailable_)status(tr("설치된 카카오톡이 중지되어 있습니다. 카카오톡 준비 버튼을 눌러 주세요."));
        else if(process=="running"&&r.body.value("client_window_state").toString("unknown")!="unknown")
            status(tr("카카오톡 창을 확인했습니다. 로그인 상태는 아직 확인하지 못했습니다."));
        else if(process=="running")status(tr("카카오톡은 실행 중입니다. 창과 로그인 상태를 확인하지 못했습니다."));
        else if(process=="unknown"&&data.value("package_installed").toBool())status(tr("카카오톡 실행/로그인 상태를 확인하지 못했습니다."));
        else if(!clientReady_&&(wineInstall_||kakaoInstall_))status(tr("서버 설치가 필요합니다. 카카오톡 준비를 눌러 주세요."));
        if(accountLoggedIn_&&r.body.value("client_window_state")!="unknown")maybeInitialRecent(r.body,bootstrap);
    });
}
void MainWindow::clearPrepareFlow(){
    prepareFlow_=wineRequested_=kakaoRequested_=startRequested_=false;
    prepareDeadline_->stop();
}
void MainWindow::prepareKakao(){
    if(!connected_||busy_||clientReady_||prepareFlow_||!(wineInstall_||kakaoInstall_||startAvailable_))return;
    if(QMessageBox::question(this,tr("카카오톡 준비"),tr("필요한 서버 설치 및 실행 작업을 각각 한 번씩 요청합니다. 로그인은 웹 화면 연결에서 직접 진행하세요. 계속할까요?"))!=QMessageBox::Yes)return;
    prepareFlow_=true;wineRequested_=kakaoRequested_=startRequested_=false;prepareDeadline_->start();
    status(tr("서버 설치 / 실행 상태 확인 중…"));refreshInstallation();
}
void MainWindow::advancePrepareFlow(){
    if(!prepareFlow_||busy_||!connected_)return;
    if(clientReady_){
        clearPrepareFlow();installationTimer_->stop();
        status(tr("카카오톡 실행 준비 완료. 웹 화면 연결에서 직접 로그인 및 모바일 인증을 진행하세요."));return;
    }
    QString path;QJsonObject body;
    if(wineInstall_&&!wineRequested_){wineRequested_=true;path="/v1/desktop-app/wine/install";}
    else if(kakaoInstall_&&!kakaoRequested_){kakaoRequested_=true;path="/v1/desktop-app/kakao/install";}
    else if(startAvailable_&&!startRequested_){startRequested_=true;path="/v1/desktop-app/lifecycle";body={{"action","start"},{"request_id",makeId()},{"confirm","KAKAO_CLIENT_ONLY"}};}
    if(path.isEmpty()){
        if(!installationTimer_->isActive())installationTimer_->start();
        status(tr("설치 / 실행 상태 확인 중… 자동 재요청하지 않습니다."));return;
    }
    request("POST",path,body,[this](const ApiResult &r){
        if(!r.ok()){fail(r,tr("설치 / 실행 요청"));return;}
        if(!prepareFlow_)return;
        status(tr("설치 / 실행 요청 접수. 완료될 때까지 상태만 확인합니다."));
        if(!installationTimer_->isActive())installationTimer_->start();
    });
}
bool MainWindow::canRevalidateRecentRow(const QJsonObject &row) const {
    const auto id=row.value("id").toString(),name=row.value("name").toString(),label=row.value("label").toString();
    if(row.value("can_open")!=true||!roomReceiptId(id)||!validRoomTitle(name)||!compositeRecentLabel(name,label))return false;
    int matches=0,ids=0;
    for(int i=0;i<recent_->count();++i){
        const auto other=recent_->item(i)->data(Qt::UserRole).toJsonObject();
        if(other.value("name")==name)++matches;
        if(other.value("id")==id)++ids;
    }
    return matches==1&&ids==1;
}
void MainWindow::markRoomsStale(bool retainRecent){
    roomReadVerified_=false;roomReactivated_=false;
    recentRevalidate_=retainRecent&&(roomsFresh_||recentRevalidate_)&&recent_->count()>0;
    roomsFresh_=false;
    // Compute before stripping opaque IDs so duplicate rows cannot become
    // spuriously unique as the first duplicate is disabled.
    QSet<int> retained;
    if(recentRevalidate_)for(int i=0;i<recent_->count();++i)
        if(canRevalidateRecentRow(recent_->item(i)->data(Qt::UserRole).toJsonObject()))retained.insert(i);
    recentRevalidate_=!retained.isEmpty();
    for(int i=0;i<recent_->count();++i){
        auto *item=recent_->item(i);
        if(retained.contains(i))continue;
        auto row=item->data(Qt::UserRole).toJsonObject();
        row.remove("id");row.remove("favorite_id");row["can_open"]=false;item->setData(Qt::UserRole,row);
        item->setFlags(item->flags()&~(Qt::ItemIsEnabled|Qt::ItemIsSelectable));
    }
    // Durable favorite IDs are not a native room proof. Disable their
    // actions until a new verified list receipt arrives.
    for(int i=0;i<favorites_->count();++i){
        auto *item=favorites_->item(i);auto row=item->data(Qt::UserRole).toJsonObject();
        row["can_open"]=false;item->setData(Qt::UserRole,row);
    }
    if(recentRevalidate_){recentListStatus_->setText(tr("이전 최근 목록 · 선택 시 서버에서 다시 확인"));return;}
    recentListStatus_->setText(initialFavoritesState_==2?tr("저장된 즐겨찾기를 확인하지 못했습니다. 목록 새로고침 필요"):
        recent_->count()?tr("이전 목록 · 목록 새로고침 필요"):
        initialFavoritesState_==1?tr("저장된 즐겨찾기 %1개 · 최근 목록 새로고침 필요").arg(favorites_->count()):
        favorites_->count()?tr("이전 목록 · 목록 새로고침 필요"):tr("목록 새로고침을 눌러 주세요."));
}
void MainWindow::clearRoomLists(){
    initialFavoritesState_=0;recent_->clear();favorites_->clear();markRoomsStale();
}
void MainWindow::readInitialFavorites(){
    if(!connected_||busy_||!api_->hasViewerToken()||connectionAuthGeneration_!=api_->authGeneration())return;
    const auto generation=connectionAuthGeneration_;
    request("GET","/v1/desktop-app/favorites",{},[this,generation](const ApiResult &r){
        if(!connected_||generation!=connectionAuthGeneration_||generation!=api_->authGeneration())return;
        const auto saved=r.body.value("favorites").toArray();
        bool valid=r.ok()&&r.body.size()==3&&r.body.value("state")=="favorites"&&r.body.value("favorite_scope")=="shared"&&
            r.body.value("favorites").isArray();
        QSet<QString> seen;
        for(const auto &value:saved){
            const auto row=value.toObject();const auto id=row.value("id").toString();
            if(!value.isObject()||row.size()!=7||!validFavoriteRow(row)||row.value("label")!=row.value("name")||
                !row.value("can_open").isBool()||row.value("can_open")!=false||seen.contains(id)){valid=false;break;}
            seen.insert(id);
        }
        if(valid){
            favorites_->clear();
            for(const auto &value:saved){
                const auto row=value.toObject();const auto title=row.value("name").toString();
                auto *item=new QListWidgetItem(QStringLiteral("★ ")+title,favorites_);
                item->setData(Qt::UserRole,row);item->setData(Qt::AccessibleTextRole,tr("즐겨찾기: %1").arg(title));
            }
            initialFavoritesState_=1;
        }else{
            initialFavoritesState_=2;
        }
        // Metadata does not establish a live recent-list or native-window ticket.
        markRoomsStale();
        if(!r.ok()&&r.status==401)fail(r,tr("저장된 즐겨찾기 조회"));
        refreshInstallation();
    });
}
void MainWindow::maybeInitialRecent(const QJsonObject &receipt,bool bootstrapRequested){
    // A new authenticated session gets one initial foreground read only
    // after positive account evidence. No retry after dispatch, including
    // failure, until the user explicitly refreshes or creates a new session.
    if(initialRecentAttempted_||receipt.value("account_state_reason")!="uia_verified"||!accountLoggedIn_||!connected_||
       !api_->hasDeviceToken()||!api_->hasViewerToken()||connectionAuthGeneration_!=api_->authGeneration())return;
    initialRecentAttempted_=true;
    if(receipt.value("server_send_active")==true||receipt.value("favorite_search_active")==true||
       busy_||favoriteFlow_||prepareFlow_||!roomId_.isEmpty()||staged_||draftUncertain_||!pendingId_.isEmpty()||!composerText(compose_).isEmpty()){
        status(tr("현재 작업 상태를 보호하기 위해 자동 조회를 건너뜁니다. 이후 목록 새로고침을 눌러 주세요."));
        return;
    }
    const auto marker=receipt.value("initial_recent_state");
    if(!marker.isUndefined()){
        if(!bootstrapRequested||!marker.isString()){
            status(tr("초기 최근 채팅 조회 결과를 확인하지 못했습니다. 목록 새로고침을 눌러 주세요."));return;
        }
        if(marker=="ready"){
            const auto recent=receipt.value("initial_recent").toObject();
            if(!validInitialRecent(recent)){
                status(tr("초기 최근 채팅 목록을 검증하지 못했습니다. 목록 새로고침을 눌러 주세요."));return;
            }
            resetRoom();applyRooms(recent);return;
        }
        if(marker!="fallback"||receipt.contains("initial_recent")){
            status(tr("자동 최근 채팅 조회를 건너뜁니다. 목록 새로고침을 눌러 주세요."));return;
        }
    }else if(receipt.contains("initial_recent")){
        status(tr("초기 최근 채팅 조회 결과를 확인하지 못했습니다. 목록 새로고침을 눌러 주세요."));return;
    }
    loadRooms(true);
}
void MainWindow::refreshRooms(){loadRooms(true);}
void MainWindow::readRoomsForeground(){loadRooms(false);}
void MainWindow::loadRooms(bool explicitRefresh){
    if(!connected_||busy_||favoriteFlow_||prepareFlow_||staged_||draftUncertain_||!pendingId_.isEmpty()||!composerText(compose_).isEmpty()||
       !api_->hasDeviceToken()||!api_->hasViewerToken()||connectionAuthGeneration_!=api_->authGeneration())return;
    if(explicitRefresh)initialRecentAttempted_=true;
    const auto generation=connectionAuthGeneration_;
    markRoomsStale();
    // Keep the displayed conversation on refusal; all room actions are
    // disabled by roomsFresh_ until a new receipt or explicit selection.
    // Only the first verified session refresh or direct user refresh can
    // ask the server to activate a window.
    // Mutation follow-up is strictly foreground-only and may return stale.
    request(explicitRefresh?"POST":"GET",explicitRefresh?"/v1/desktop-app/rooms/refresh":"/v1/desktop-app/rooms?foreground_only=true",{},[this,explicitRefresh,generation](const ApiResult &r){
        if(!connected_||generation!=connectionAuthGeneration_)return;
        if(generation!=api_->authGeneration()){markRoomsStale();return;}
        if(!r.ok()){fail(r,tr("채팅 목록 조회"));return;}
        if(r.body.value("state")!="recent"||r.body.value("list_state")!="read"||
           !r.body.value("rooms").isArray()||!r.body.value("favorites").isArray()){
            status(tr("최근 목록을 확인하지 못했습니다. 이전 목록을 유지합니다. 목록 새로고침을 눌러 주세요."));return;
        }
        if(explicitRefresh)resetRoom();
        applyRooms(r.body);
    });
}
void MainWindow::applyRooms(const QJsonObject &receipt){
    const auto populate=[](QListWidget *list,const QJsonArray &rows,int max,bool savedFavorites){
        for(int i=0;i<rows.size()&&i<max;i++){
            const auto row=rows.at(i).toObject();const QString id=row.value("id").toString();if(id.isEmpty())continue;
            const QString title=row.value("name").toString();
            QString label;
            if(savedFavorites){
                // The saved list shows only a star and room title; never
                // expose a stored message preview or inline proof state.
                if(title.isEmpty())continue;
                label=QStringLiteral("★ ")+title;
            }else{
                label=row.value("label").toString(title);
                if(!row.value("can_open").toBool())label+=QObject::tr(" · 재확인 필요");
                else if(row.value("favorite").toBool())label=QStringLiteral("★ ")+label;
            }
            auto *item=new QListWidgetItem(label,list);item->setData(Qt::UserRole,row);
            if(savedFavorites)item->setData(Qt::AccessibleTextRole,QObject::tr("즐겨찾기: %1").arg(title));
        }
    };
    recent_->clear();favorites_->clear();
    const auto saved=receipt.value("favorites").toArray();
    populate(recent_,receipt.value("rooms").toArray(),5,false);populate(favorites_,saved,saved.size(),true);
    initialFavoritesState_=1;roomsFresh_=true;recentRevalidate_=false;installationTimer_->stop();
    const auto note=tr("최근 채팅 %1개 확인 (최대 5개)").arg(recent_->count());
    recentListStatus_->setText(note);status(note+tr(". 확인된 항목을 선택하면 채팅방이 열립니다."));
}
QJsonObject MainWindow::matchingFavorite(const QJsonObject &row) const {
    if(!roomsFresh_||row.value("favorite").toBool()||row.contains("favorite_id")||!row.value("can_open").toBool())return {};
    const auto name=row.value("name").toString(),label=row.value("label").toString();
    if(!validRoomTitle(name)||!compositeRecentLabel(name,label)||!roomReceiptId(row.value("id").toString()))return {};
    int matches=0;
    for(int i=0;i<recent_->count();++i)if(recent_->item(i)->data(Qt::UserRole).toJsonObject().value("name")==name)++matches;
    if(matches!=1)return {};
    QJsonObject saved;matches=0;
    for(int i=0;i<favorites_->count();++i){
        const auto candidate=favorites_->item(i)->data(Qt::UserRole).toJsonObject();
        if(candidate.value("name")!=name)continue;
        ++matches;
        if(validFavoriteRow(candidate)&&candidate.value("can_open")==false)saved=candidate;
    }
    if(matches!=1||saved.isEmpty())return {};
    for(int i=0;i<recent_->count();++i)
        if(recent_->item(i)->data(Qt::UserRole).toJsonObject().value("favorite_id")==saved.value("id"))return {};
    return saved;
}
void MainWindow::chooseRoom(QListWidgetItem *item){
    if(!connected_||busy_||favoriteFlow_||(!roomsFresh_&&!recentRevalidate_)||prepareFlow_||!item||item->listWidget()!=recent_||staged_||draftUncertain_||!pendingId_.isEmpty())return;
    const auto row=item->data(Qt::UserRole).toJsonObject();
    const auto rowId=row.value("id").toString();
    if(!roomReceiptId(rowId)||rowId==openedRowId_||!(item->flags()&Qt::ItemIsEnabled)||
       (recentRevalidate_&&!canRevalidateRecentRow(row)))return;
    if(!composerText(compose_).isEmpty()){status(tr("작성 중인 내용이 있습니다. 먼저 내용을 확인하고 비운 후 채팅방을 선택하세요."));return;}
    if(!row.value("can_open").toBool()){status(tr("채팅방을 정확히 확인하지 못해 열지 않았습니다. 즐겨찾기 재연결 또는 최근 목록을 확인하세요."));return;}
    const auto saved=matchingFavorite(row);
    if(saved.isEmpty()){openRecentRow(row);return;}
    if(!accountLoggedIn_||!api_->hasDeviceToken()||!api_->hasViewerToken())return;
    favoriteFlow_=true;favoriteAuthGeneration_=api_->authGeneration();installationTimer_->stop();resetRoom();
    showFavoriteChoice(tr("이 최근 채팅이 저장된 즐겨찾기와 같은 방인지 직접 확인하세요. 이름만으로는 동일성을 확정할 수 없습니다.")+
        QStringLiteral("\n")+tr("즐겨찾기: ")+saved.value("name").toString()+QStringLiteral("\n")+tr("최근 채팅: ")+row.value("label").toString(),
        tr("연결해 열기"),tr("일반 열기"),[this,row,saved](bool accepted){
            favoriteFlow_=false;openRecentRow(row,accepted?saved:QJsonObject());
        });
    if(favoriteChoice_)favoriteChoiceDismiss_->show();
}
void MainWindow::openRecentRow(const QJsonObject &row,const QJsonObject &saved){
    const auto rowId=row.value("id").toString(),name=row.value("name").toString();
    if(!connected_||busy_||favoriteFlow_||(!roomsFresh_&&!recentRevalidate_)||!roomReceiptId(rowId)||!validRoomTitle(name))return;
    const bool stale=recentRevalidate_;
    if(stale&&(!saved.isEmpty()||!canRevalidateRecentRow(row)))return;
    const auto authGeneration=api_->authGeneration();
    const bool binding=!saved.isEmpty();
    QJsonObject expectedSaved=saved;
    if(!binding&&row.contains("favorite_id")){
        for(int i=0;i<favorites_->count();++i){
            const auto f=favorites_->item(i)->data(Qt::UserRole).toJsonObject();
            if(validFavoriteRow(f)&&f.value("id")==row.value("favorite_id")&&f.value("name")==name){expectedSaved=f;break;}
        }
    }
    QJsonObject body{{"action",binding?"favorite_open_recent":"open"},{"id",rowId}};
    if(binding)body["favorite_id"]=saved.value("id");
    resetRoom();openedRowId_=rowId;status(tr("선택한 채팅방의 동일성 확인 중…"));
    request("POST","/v1/desktop-app/rooms",body,[this,rowId,name,stale,binding,expectedSaved,authGeneration](const ApiResult &r){
        if(!connected_||api_->authGeneration()!=authGeneration){markRoomsStale();resetRoom();return;}
        if(!r.ok()){markRoomsStale();fail(r,tr("채팅방 열기"));return;}
        const auto retained=r.body.value("recent_revalidate")==true;
        const bool evidence=hasWriteEvidence(r.body);
        const auto fid=expectedSaved.value("id").toString(),kind=expectedSaved.value("kind").toString();
        if(r.body.value("state")!="opened"||r.body.contains("room_access")||!roomReceiptId(r.body.value("room_id").toString())||
           r.body.value("name")!=name||!recentRevalidationReceipt(r.body)||(stale&&!retained)||
           (binding&&!evidence)||(evidence&&(expectedSaved.isEmpty()||!validExactRecentEvidence(r.body,fid,kind)))||
           (!evidence&&r.body.contains("favorite_id"))){
            markRoomsStale();resetRoom();status(tr("채팅방 식별값 미확인. 작업을 중단합니다."));return;
        }
        if(retained)markRoomsStale(true);
        if(evidence){
            for(int i=0;i<recent_->count();++i){
                auto *item=recent_->item(i);auto selected=item->data(Qt::UserRole).toJsonObject();
                if(selected.value("id")==rowId){selected["favorite_id"]=fid;selected["favorite"]=true;item->setData(Qt::UserRole,selected);item->setText(QStringLiteral("★ ")+selected.value("label").toString());}
            }
            for(int i=0;i<favorites_->count();++i){
                auto *item=favorites_->item(i);auto selected=item->data(Qt::UserRole).toJsonObject();
                if(selected.value("id")==fid){selected["kind"]=r.body.value("bound_kind");item->setData(Qt::UserRole,selected);}
            }
        }
        roomReactivated_=retained;
        roomId_=r.body.value("room_id").toString();roomName_=name;roomTitle_->setText(roomName_);readRoom();
    });
}
void MainWindow::finishFavorite(const QString &message){
    clearFavoriteChoice();favoriteFlow_=false;
    markRoomsStale();
    status(message);
}
void MainWindow::clearFavoriteChoice(){
    favoriteChoice_={};
    if(favoriteChoiceTimer_)favoriteChoiceTimer_->stop();
    if(favoriteChoiceDismiss_)favoriteChoiceDismiss_->hide();
    if(favoriteChoicePanel_)favoriteChoicePanel_->hide();
    if(favoriteChoiceText_)favoriteChoiceText_->clear();
}
void MainWindow::showFavoriteChoice(const QString &message,const QString &yes,const QString &no,std::function<void(bool)> choice){
    clearFavoriteChoice();
    favoriteChoice_=std::move(choice);
    favoriteChoiceText_->setText(message);favoriteChoiceYes_->setText(yes);favoriteChoiceNo_->setText(no);
    favoriteChoiceDeadline_=QDeadlineTimer(110000);favoriteChoiceTimer_->start(110000);
    favoriteChoicePanel_->show();status(tr("즐겨찾기 확인을 기다리고 있습니다."));updateControls();
}
void MainWindow::chooseFavoriteAction(bool accepted){
    if(!favoriteChoice_)return;
    if(!favoriteFlow_||!connected_||!accountLoggedIn_||!api_->hasDeviceToken()||!api_->hasViewerToken()||busy_||
       staged_||draftUncertain_||!pendingId_.isEmpty()||!composerText(compose_).isEmpty()||api_->authGeneration()!=favoriteAuthGeneration_||favoriteChoiceDeadline_.hasExpired()){
        finishFavorite(tr("서버 연결 또는 확인 상태가 변경되었습니다. 채팅방을 열지 않았습니다."));updateControls();return;
    }
    auto choice=std::move(favoriteChoice_);
    clearFavoriteChoice();choice(accepted);updateControls();
}
bool MainWindow::acceptReactivated(const QJsonObject &receipt,const QString &id,const QString &name,const QString &kind,bool requireReadOnly,bool cleanup){
    const auto room=receipt.value("room_id").toString(),actual=receipt.value("room_kind").toString();
    const bool readOnly=receipt.value("room_access")=="read_only"&&validRoomKind(actual);
    const bool evidence=hasWriteEvidence(receipt);
    const bool writable=evidence?validExactRecentEvidence(receipt,id,kind,true):
        !receipt.contains("room_access")&&validRoomKind(actual)&&actual!="unknown"&&actual==kind;
    if(receipt.value("state")!="favorite_reactivated"||receipt.value("favorite_id")!=id||receipt.value("name")!=name||
       !roomReceiptId(room)||(!readOnly&&!writable)||(requireReadOnly&&!readOnly)||
       (evidence&&(readOnly||requireReadOnly))||!recentRevalidationReceipt(receipt)||
       (cleanup?receipt.value("cleanup")!=true||!readOnly||receipt.contains("recent_revalidate"):receipt.contains("cleanup"))||
       (requireReadOnly&&receipt.value("recent_revalidate")==true&&!recentRevalidate_)||
       (actual!="unknown"&&kind!="unknown"&&actual!=kind)||receipt.contains("recent")||receipt.contains("rooms")||
       receipt.contains("favorites")||receipt.contains("list_state")||receipt.contains("confirmation_id")||
       receipt.contains("verification")||receipt.contains("label"))return false;
    favoriteFlow_=false;resetRoom();markRoomsStale(receipt.value("recent_revalidate")==true);
    roomId_=room;roomName_=name;roomReadOnly_=readOnly;roomReactivated_=true;roomCleanupPending_=cleanup;openedRowId_=id;
    roomTitle_->setText(name);status(tr("기존 대화창을 확인했습니다. 이전 최근 목록은 갱신되지 않았습니다."));
    readRoomImpl(cleanup);return true;
}
void MainWindow::openFavorite(QListWidgetItem *item){
    if(!accountLoggedIn_||roomCleanupPending_||!item||item->listWidget()!=favorites_||!connected_||!api_->hasDeviceToken()||!api_->hasViewerToken()||
       busy_||favoriteFlow_||prepareFlow_||staged_||draftUncertain_||!pendingId_.isEmpty()||!composerText(compose_).isEmpty())return;
    const auto row=item->data(Qt::UserRole).toJsonObject();
    if(!validFavoriteRow(row)){status(tr("즐겨찾기 등록 정보가 정확하지 않습니다. 목록을 새로고침하세요."));return;}
    const auto id=row.value("id").toString(),name=row.value("name").toString(),kind=row.value("kind").toString();
    // A repeated explicit favorite click can restore a background native
    // room even if this UI still displays the same previous selection.
    // A new search can invalidate every old row and room proof. Publish no
    // room token until the server completes the entire verified sequence.
    favoriteFlow_=true;favoriteAuthGeneration_=api_->authGeneration();installationTimer_->stop();resetRoom();markRoomsStale(true);
    status(tr("즐겨찾기 검색 후보를 확인 중…"));
    request("POST","/v1/desktop-app/rooms",{{"action","favorite_prepare_auto"},{"id",id}},[this,id,name,kind](const ApiResult &r){
        handleFavoriteOpen(r,id,name,kind,false);
    });
}
void MainWindow::handleFavoriteOpen(const ApiResult &r,const QString &id,const QString &name,const QString &kind,bool selectedSplit){
        if(!favoriteFlow_||!connected_||api_->authGeneration()!=favoriteAuthGeneration_){finishFavorite(tr("서버 연결 상태가 변경되었습니다. 채팅방을 열지 않았습니다."));return;}
        if(!r.ok()){finishFavorite(tr("즐겨찾기를 찾지 못했습니다. 자동 재시도하지 않습니다."));fail(r,tr("즐겨찾기 검색"));return;}
        const auto state=r.body.value("state").toString();
        if(state=="favorite_ready"){
            const auto confirmation=r.body.value("confirmation_id").toString();
            if(selectedSplit||r.body.size()!=3||r.body.value("favorite_id")!=id||!roomReceiptId(confirmation)){
                finishFavorite(tr("검색 준비 결과를 확인하지 못했습니다."));return;
            }
            status(tr("검색 결과 열기 중…"));
            request("POST","/v1/desktop-app/rooms",{{"action","favorite_select_auto"},{"id",confirmation},{"favorite_id",id}},
                [this,id,name,kind](const ApiResult &result){handleFavoriteOpen(result,id,name,kind,true);});
            return;
        }
        if(state=="favorite_reactivated"){if(!acceptReactivated(r.body,id,name,kind,selectedSplit,selectedSplit))finishFavorite(tr("기존 방 식별값 미확인. 작업을 중단합니다."));return;}
        // Only this pre-search candidate can retain the individually revalidatable
        // display tickets while comparing the full row shown to the user.
        markRoomsStale(!selectedSplit&&state=="favorite_existing_candidate"&&r.body.contains("recent_match"));
        if(state=="favorite_partial"){finishFavorite(favoriteFailureMessage(r.body));return;}
        const auto confirmation=r.body.value("confirmation_id").toString();
        if(state=="favorite_blocked"){
            if(r.body.value("can_cancel")!=true||r.body.value("favorite_id").toString()!=id||
                !roomReceiptId(confirmation)||r.body.contains("room_id")){
                finishFavorite(favoriteFailureMessage(r.body));return;
            }
            showFavoriteChoice(tr("이번 요청이 만든 검색어만 정리할까요? 채팅방을 열거나 다른 내용은 삭제하지 않습니다."),
                tr("검색어 정리"),tr("유지"),[this,id,confirmation](bool accepted){
                if(!accepted){finishFavorite(tr("검색어를 정리하지 않았습니다. 화면 연결에서 확인해 주세요."));return;}
            request("POST","/v1/desktop-app/rooms",{{"action","favorite_cancel"},{"id",confirmation},{"favorite_id",id}},
                [this,id](const ApiResult &result){
                    if(!favoriteFlow_||!connected_||api_->authGeneration()!=favoriteAuthGeneration_){finishFavorite(tr("서버 연결 상태가 변경되었습니다."));return;}
                    if(!result.ok()){finishFavorite(tr("검색어 정리 결과를 확인하지 못했습니다."));fail(result,tr("검색어 정리"));return;}
                    finishFavorite(result.body.value("state")=="favorite_cancelled"&&result.body.value("favorite_id").toString()==id
                        ?tr("이번 요청의 검색어 정리를 확인했습니다. 목록 새로고침 후 다시 확인하세요.")
                        :favoriteFailureMessage(result.body));
                });
            });
            return;
        }
        const auto verification=r.body.value("verification").toString();
        if(!selectedSplit&&(state=="opened"||state=="favorite_opened_read_only")){
            const auto actual=r.body.value("room_kind").toString(),room=r.body.value("room_id").toString();
            if((verification!="visible_only"&&verification!="complete")||
               r.body.value("favorite_id")!=id||r.body.value("name")!=name||!roomReceiptId(room)||
               r.body.value("room_access")!="read_only"||!validRoomKind(actual)||
               (actual!="unknown"&&kind!="unknown"&&actual!=kind)||hasWriteEvidence(r.body)||
               r.body.contains("recent_revalidate")||r.body.contains("confirmation_id")||r.body.contains("label")){
                finishFavorite(tr("자동 검색 결과 검증 정보가 일치하지 않습니다."));return;
            }
            const bool cleanup=state=="favorite_opened_read_only";
            const auto recent=r.body.value("recent").toObject();
            if(cleanup){
                const QHash<QString,QString> cleanupReasons{{"clear_search","app_favorite_clear_unverified"},
                    {"refresh_tabs","app_favorite_refresh_unverified"},{"recent","app_favorite_refresh_unverified"},
                    {"reactivate","app_favorite_room_changed"}};
                const auto stage=r.body.value("stage").toString(),reason=r.body.value("reason").toString();
                if(!cleanupReasons.contains(stage)||cleanupReasons.value(stage)!=reason||r.body.contains("recent")){
                    finishFavorite(tr("읽기 전용 방 정리 상태를 확인하지 못했습니다."));return;
                }
            }else{
                bool binding=false;
                for(const auto &value:recent.value("favorites").toArray()){
                    const auto row=value.toObject();
                    if(row.value("id")==id&&row.value("can_open")!=false)binding=true;
                }
                for(const auto &value:recent.value("rooms").toArray())
                    if(value.toObject().value("favorite_id")==id)binding=true;
                if(binding||!validFavoriteRecent(recent,id,name,kind)||r.body.contains("stage")||r.body.contains("reason")){
                    finishFavorite(tr("선택한 방 또는 최신 목록을 정확히 검증하지 못했습니다."));return;
                }
            }
            favoriteFlow_=false;resetRoom();
            if(cleanup)markRoomsStale();else applyRooms(recent);
            roomSearchVerification_=verification;roomCleanupPending_=cleanup;roomReadOnly_=true;
            openedRowId_=id;roomId_=room;roomName_=name;roomTitle_->setText(name);
            for(int i=0;i<favorites_->count();++i)
                if(favorites_->item(i)->data(Qt::UserRole).toJsonObject().value("id")==id)favorites_->setCurrentItem(favorites_->item(i));
            readRoom();return;
        }
        // The automatic endpoint never asks this client to confirm a search
        // candidate. An unlinked existing window is a distinct explicit choice.
        if(selectedSplit||state!="favorite_existing_candidate"||verification!="existing_window"||
           r.body.value("favorite_id")!=id||r.body.value("name")!=name||hasWriteEvidence(r.body)||
           r.body.contains("recent_revalidate")||!roomReceiptId(confirmation)||r.body.contains("label")||
           r.body.contains("room_id")||r.body.contains("room_access")||r.body.contains("recent")){
            finishFavorite(tr("검색 후보를 검증하지 못했습니다. 채팅방을 열지 않았습니다."));return;
        }
        const bool linkRecent=r.body.contains("recent_match");
        const auto label=r.body.value("recent_match").toString();
        if(linkRecent){
            bool matches=false;
            for(int i=0;i<recent_->count();++i){
                const auto row=recent_->item(i)->data(Qt::UserRole).toJsonObject();
                if(row.value("name")==name&&row.value("label")==label&&canRevalidateRecentRow(row))matches=true;
            }
            if(!matches){finishFavorite(tr("최근 채팅 원문을 확인하지 못했습니다."));return;}
        }
        const auto message=linkRecent?tr("이 최근 채팅이 저장한 즐겨찾기인가요?")+QStringLiteral("\n")+label+
            QStringLiteral("\n")+tr("동일한 실제 창으로 검증되면 입력할 수 있어요. 메시지는 보내지 않습니다."):
            tr("같은 이름의 기존 대화창을 찾았지만 저장된 방과 연결되었는지 확인하지 못했습니다. 읽기 전용으로 열까요?")+
            QStringLiteral("\n")+tr("즐겨찾기: ")+name;
        showFavoriteChoice(message,linkRecent?tr("연결해 열기"):tr("확인"),tr("취소"),[this,id,name,kind,confirmation,linkRecent](bool accepted){
            status(accepted?tr("기존 방을 다시 검증 중…"):tr("확인 취소 중…"));
            request("POST","/v1/desktop-app/rooms",{{"action",accepted?(linkRecent?"favorite_confirm_write":"favorite_confirm_existing"):"favorite_cancel"},{"id",confirmation},{"favorite_id",id}},
                [this,id,name,kind,accepted,linkRecent](const ApiResult &result){
                    if(!favoriteFlow_||!connected_||api_->authGeneration()!=favoriteAuthGeneration_){finishFavorite(tr("서버 연결 상태가 변경되었습니다."));return;}
                    if(!result.ok()){finishFavorite(tr("즐겨찾기 동작을 확인하지 못했습니다. 자동으로 반복하지 않습니다."));fail(result,tr("즐겨찾기 동작"));return;}
                    if(!accepted){
                        finishFavorite(result.body.value("state")=="favorite_cancelled"&&result.body.value("favorite_id")==id?
                            tr("기존 대화창 확인을 취소했습니다."):tr("검색 취소 상태가 불확실합니다. 화면 연결에서 확인해 주세요."));return;
                    }
                    if((linkRecent&&!validExactRecentEvidence(result.body,id,kind))||
                       !acceptReactivated(result.body,id,name,kind,!linkRecent))finishFavorite(tr("기존 창 연결 확인 실패. 작업을 중단합니다."));
                });
        });
}

void MainWindow::bindFavoriteSearch(){
    if(!bindSearch_->isEnabled()||!roomReadVerified_||roomReadAuthGeneration_!=api_->authGeneration()||!roomReadOnly_||roomCleanupPending_)return;
    const auto id=openedRowId_,name=roomName_;
    QJsonObject saved;
    for(int i=0;i<favorites_->count();++i){
        const auto row=favorites_->item(i)->data(Qt::UserRole).toJsonObject();
        if(validFavoriteRow(row)&&row.value("id")==id&&row.value("name")==name){saved=row;break;}
    }
    if(saved.isEmpty())return;
    const auto kind=saved.value("kind").toString();
    favoriteFlow_=true;favoriteAuthGeneration_=api_->authGeneration();resetRoom();markRoomsStale();
    request("POST","/v1/desktop-app/rooms",{{"action","favorite_bind_search"},{"id",id}},[this,id,name,kind](const ApiResult &r){
        if(!favoriteFlow_||!connected_||api_->authGeneration()!=favoriteAuthGeneration_){finishFavorite(tr("서버 연결 상태가 변경되었습니다."));return;}
        if(!r.ok()){finishFavorite(tr("작성 연결 검색을 확인하지 못했습니다. 자동 재시도하지 않습니다."));fail(r,tr("작성 연결"));return;}
        const auto verify=r.body.value("verification").toString(),confirmation=r.body.value("confirmation_id").toString(),label=r.body.value("label").toString();
        if(r.body.value("state")=="favorite_blocked"&&r.body.value("can_cancel")==true&&
           r.body.value("favorite_id")==id&&roomReceiptId(confirmation)&&!r.body.contains("room_id")){
            showFavoriteChoice(tr("이번 작성 연결 요청이 만든 검색어만 정리할까요?"),tr("검색어 정리"),tr("유지"),[this,id,confirmation](bool accepted){
                if(!accepted){finishFavorite(tr("검색어를 정리하지 않았습니다."));return;}
                request("POST","/v1/desktop-app/rooms",{{"action","favorite_cancel"},{"id",confirmation},{"favorite_id",id}},[this,id](const ApiResult &result){
                    if(!favoriteFlow_||!connected_||api_->authGeneration()!=favoriteAuthGeneration_){finishFavorite(tr("서버 연결 상태가 변경되었습니다."));return;}
                    if(!result.ok()){finishFavorite(tr("검색어 정리 결과 미확인."));fail(result,tr("검색어 정리"));return;}
                    finishFavorite(result.body.value("state")=="favorite_cancelled"&&result.body.value("favorite_id")==id?
                        tr("이번 요청의 검색어 정리 완료."):tr("검색어 정리 결과 미확인."));
                });
            });return;
        }
        if(r.body.value("state")!="favorite_write_candidate"||(verify!="visible_only"&&verify!="complete")||
           r.body.value("favorite_id")!=id||r.body.value("name")!=name||!roomReceiptId(confirmation)||
           !compositeRecentLabel(name,label)||hasWriteEvidence(r.body)||r.body.contains("room_id")||r.body.contains("room_access")||r.body.contains("recent")||r.body.contains("recent_revalidate")){
            finishFavorite(favoriteFailureMessage(r.body));return;
        }
        showFavoriteChoice(tr("작성 권한 연결: 실제 검색 결과가 저장된 즐겨찾기와 같은 방인지 직접 비교하세요.")+
            (verify=="visible_only"?tr(" 화면 밖에 같은 이름의 방이 있을 수 있습니다."):QString())+
            QStringLiteral("\n")+tr("즐겨찾기: ")+name+QStringLiteral("\n")+tr("검색 후보: ")+label,
            tr("작성 연결"),tr("취소"),[this,id,name,kind,confirmation,verify](bool accepted){
            request("POST","/v1/desktop-app/rooms",{{"action",accepted?"favorite_select_write":"favorite_cancel"},{"id",confirmation},{"favorite_id",id}},
                [this,id,name,kind,accepted,verify](const ApiResult &result){
                    if(!favoriteFlow_||!connected_||api_->authGeneration()!=favoriteAuthGeneration_){finishFavorite(tr("서버 연결 상태가 변경되었습니다."));return;}
                    if(!result.ok()){finishFavorite(tr("작성 연결 결과 미확인. 자동 재시도하지 않습니다."));fail(result,tr("작성 연결"));return;}
                    if(!accepted){finishFavorite(result.body.value("state")=="favorite_cancelled"&&result.body.value("favorite_id")==id?
                        tr("작성 연결을 취소했습니다."):tr("취소 상태 미확인."));return;}
                    const auto &body=result.body;
                    const auto actual=body.value("room_kind").toString(),room=body.value("room_id").toString();
                    if(body.value("state")!="favorite_reactivated"||body.value("favorite_id")!=id||body.value("name")!=name||
                       !roomReceiptId(room)||!validRoomKind(actual)||(kind!="unknown"&&actual!=kind)||
                       body.value("room_access")!="read_only"||body.value("cleanup_write")!=true||body.value("verification")!=verify||
                       hasWriteEvidence(body)||body.contains("recent")||body.contains("recent_revalidate")||body.contains("cleanup")||
                       body.contains("confirmation_id")||body.contains("label")||body.contains("can_cancel")){
                        finishFavorite(tr("작성 연결 검증 미완료. 전송하지 않습니다."));return;
                    }
                    favoriteFlow_=false;resetRoom();markRoomsStale();roomSearchVerification_=verify;
                    roomCleanupPending_=roomReadOnly_=roomReactivated_=true;
                    openedRowId_=id;roomId_=room;roomName_=name;roomTitle_->setText(name);
                    readRoomImpl(true,true,actual);
                });
        });
    });
}
void MainWindow::toggleFavorite(){
    if(!roomsFresh_||!favorite_->isEnabled())return;
    auto selected=recent_->selectedItems();const bool fromRecent=!selected.isEmpty();if(!fromRecent)selected=favorites_->selectedItems();
    if(selected.size()!=1||busy_)return;
    auto row=selected.first()->data(Qt::UserRole).toJsonObject();
    const bool remove=row.value("favorite").toBool();
    const QString id=(remove&&fromRecent?row.value("favorite_id"):row.value("id")).toString();
    if(id.isEmpty()){status(tr("즐겨찾기 식별값을 확인하지 못했습니다. 목록을 새로고침하세요."));return;}
    const QString action=remove?QStringLiteral("unfavorite"):QStringLiteral("favorite");
    request("POST","/v1/desktop-app/rooms",{{"action",action},{"id",id}},[this](const ApiResult &r){
        if(!r.ok()){markRoomsStale();fail(r,tr("즐겨찾기 변경"));return;}readRoomsForeground();
    });
}
QJsonObject MainWindow::rebindCandidate() const {
    const auto chosen=favorites_->selectedItems();
    if(chosen.size()!=1)return {};
    const auto favorite=chosen.first()->data(Qt::UserRole).toJsonObject();
    const auto name=favorite.value("name").toString();
    if(name.isEmpty()||favorite.value("id").toString().isEmpty()||favorite.value("can_open").toBool())return {};
    QJsonObject candidate;int matches=0;
    for(int i=0;i<recent_->count();++i){
        const auto row=recent_->item(i)->data(Qt::UserRole).toJsonObject();
        if(row.value("name").toString()!=name)continue;
        ++matches;
        if(row.value("can_open").toBool()&&!row.value("id").toString().isEmpty()&&!row.value("favorite").toBool())
            candidate=row;
    }
    return matches==1?candidate:QJsonObject();
}
void MainWindow::rebindFavorite(){
    if(!roomsFresh_||!rebind_->isEnabled())return;
    const auto chosen=favorites_->selectedItems();
    const auto candidate=rebindCandidate();
    if(chosen.size()!=1||candidate.isEmpty())return;
    const auto favorite=chosen.first()->data(Qt::UserRole).toJsonObject();
    const QString favoriteId=favorite.value("id").toString();
    const QString rowId=candidate.value("id").toString();
    QMessageBox confirm(QMessageBox::Question,tr("즐겨찾기 재연결"),
        tr("오래된 즐겨찾기와 현재 최근 채팅 항목의 표시를 직접 비교하세요. 이름만으로 같은 채팅방임을 확정할 수 없습니다. 같은 대상임을 직접 확인했나요?"),
        QMessageBox::Yes|QMessageBox::No,this);
    confirm.setTextFormat(Qt::PlainText);
    confirm.setInformativeText(tr("기존 즐겨찾기: ")+favorite.value("name").toString()+
        QStringLiteral("\n")+tr("현재 최근 채팅: ")+candidate.value("label").toString(candidate.value("name").toString()));
    confirm.setDefaultButton(QMessageBox::No);
    if(confirm.exec()!=QMessageBox::Yes)return;
    request("POST","/v1/desktop-app/rooms",{{"action","rebind"},{"id",rowId},{"favorite_id",favoriteId}},[this](const ApiResult &r){
        if(!r.ok()){markRoomsStale();fail(r,tr("즐겨찾기 재연결"));return;}readRoomsForeground();
    });
}
QString MainWindow::roomPath()const {return QStringLiteral("/v1/desktop-app/room?room_id=")+QString::fromLatin1(QUrl::toPercentEncoding(roomId_));}
void MainWindow::readRoom(){readRoomImpl(false);}
void MainWindow::readRoomImpl(bool cleanup,bool writeCleanup,const QString &boundKind){
    if(!connected_||busy_||favoriteFlow_||(!roomsFresh_&&!roomCleanupPending_&&!roomReactivated_)||roomId_.isEmpty())return;
    roomReadVerified_=false;
    const auto readGeneration=api_->authGeneration();
    const auto room=roomId_,id=openedRowId_;
    request("GET",roomPath(),{},[this,readGeneration,cleanup,writeCleanup,boundKind,room,id](const ApiResult &r){
        const bool finalWriteRead=!cleanup&&!boundKind.isEmpty();
        const auto invalidateFinalWrite=[this,finalWriteRead]{
            if(finalWriteRead){roomReadOnly_=true;roomCleanupPending_=true;}
        };
        if(!r.ok()){markRoomsStale();invalidateFinalWrite();clearMessages();if(staged_){staged_=false;draftUncertain_=true;}fail(r,tr("채팅방 읽기"));return;}
        if(r.body.value("room_id").toString()!=roomId_||r.body.value("name").toString()!=roomName_||
           (roomReadOnly_?r.body.value("room_access")!="read_only":r.body.contains("room_access"))){markRoomsStale();invalidateFinalWrite();clearMessages();staged_=false;draftUncertain_=true;status(tr("채팅방이 바뀌었거나 확인되지 않습니다. 전송하지 않습니다."));return;}
        if(api_->authGeneration()!=readGeneration){markRoomsStale();invalidateFinalWrite();clearMessages();return;}
        roomReadVerified_=true;roomReadAuthGeneration_=readGeneration;
        renderMessages(r.body);status(roomCleanupPending_?tr("읽기 전용 · 검색어/목록 정리 미완료. 이전 목록은 갱신되지 않았습니다."):tr("현재 화면에 보이는 메시지만 표시합니다. 읽지 못한 항목이 있을 수 있습니다."));
        if(cleanup&&roomCleanupPending_&&roomReadOnly_&&room==roomId_&&id==openedRowId_&&roomReceiptId(id)){
            status(tr("대화 표시 완료 · 검색어 정리 중…"));
            request("POST","/v1/desktop-app/rooms",{{"action",writeCleanup?"favorite_cleanup_write":"favorite_cleanup_auto"},{"id",room},{"favorite_id",id}},
                [this,room,id,readGeneration,writeCleanup,boundKind](const ApiResult &result){
                    if(!connected_||api_->authGeneration()!=readGeneration||room!=roomId_||id!=openedRowId_||!roomReadOnly_)return;
                    if(writeCleanup){
                        const auto &body=result.body;
                        const auto newRoom=body.value("room_id").toString(),actual=body.value("room_kind").toString();
                        if(!result.ok()||body.value("state")!="favorite_reactivated"||body.value("favorite_id")!=id||body.value("name")!=roomName_||
                           !roomReceiptId(newRoom)||newRoom==room||!validRoomKind(actual)||actual!=boundKind||body.value("bound_kind")!=actual||
                           body.value("write_evidence")!="exact_search_row"||body.contains("room_access")||body.contains("cleanup")||body.contains("cleanup_write")||
                           body.value("verification")!=roomSearchVerification_||body.contains("recent")||body.contains("recent_revalidate")||body.contains("confirmation_id")||
                           body.contains("label")||body.contains("can_cancel")){
                            markRoomsStale();roomReadVerified_=false;
                            status(tr("작성 연결 정리 결과 미확인. 읽기 전용을 유지합니다. 자동 재시도하지 않습니다."));
                            if(result.status==401)fail(result,tr("작성 연결 정리"));
                            return;
                        }
                        // Do not enable compose until the independent read
                        // confirms the freshly issued writable room token.
                        for(int i=0;i<favorites_->count();++i){
                            auto *item=favorites_->item(i);auto saved=item->data(Qt::UserRole).toJsonObject();
                            if(saved.value("id")==id){saved["kind"]=actual;item->setData(Qt::UserRole,saved);}
                        }
                        roomId_=newRoom;roomReadVerified_=false;roomReadOnly_=false;roomCleanupPending_=false;roomReactivated_=true;roomSearchVerification_.clear();
                        readRoomImpl(false,false,actual);return;
                    }
                    if(!result.ok()||result.body.size()!=2||result.body.value("state")!="favorite_cleaned"||result.body.value("favorite_id")!=id){
                        markRoomsStale();roomReadVerified_=false;
                        status(tr("검색어 정리 결과 미확인. 이전 목록은 갱신하지 않았습니다. 자동 재시도하지 않습니다."));
                        if(result.status==401)fail(result,tr("검색어 정리"));
                        return;
                    }
                    roomCleanupPending_=false;status(tr("검색어 정리 완료 · 최근 목록은 새로고침해 주세요."));
                });
        }
    });
}
void MainWindow::clearMessages(){while(auto *item=messages_->takeAt(0)){if(item->widget())delete item->widget();delete item;}}
void MainWindow::renderMessages(const QJsonObject &data){
    clearMessages();
    const auto rows=data.value("messages").toArray();
    for(const auto &value:rows){
        auto row=value.toObject();
        const auto readStatus=row.value("status").toString();
        const bool conflict=readStatus=="provider_conflict";
        const auto direction=conflict?QString():row.value("direction").toString();
        auto *line=new QWidget(scroll_->widget());auto *layout=new QHBoxLayout(line);layout->setContentsMargins(4,0,4,0);
        auto *bubble=new QWidget(line);bubble->setObjectName(direction=="outgoing"?"outgoingBubble":direction=="incoming"?"incomingBubble":"unknownBubble");
        bubble->setMaximumWidth(560);
        auto *box=new QVBoxLayout(bubble);box->setContentsMargins(12,8,12,8);box->setSpacing(5);
        auto *directionLabel=plainLabel(direction=="outgoing"?tr("나"):direction=="incoming"?tr("상대방"):tr("방향 미확인"),bubble);directionLabel->setProperty("role","bubbleMeta");box->addWidget(directionLabel);
        auto body=row.value("body").toString(row.value("text").toString());
        if(body.isEmpty()||(!readStatus.isEmpty()&&readStatus!="read"))body=tr("본문을 확인하지 못했어요.");
        if(readStatus=="photo")body=tr("사진 · 미리보기 미지원");
        else if(readStatus=="video")body=tr("동영상 · 미리보기 미지원");
        else if(readStatus=="file")body=tr("파일 · 미리보기 미지원");
        else if(conflict&&validRawParentName(row.value("raw_parent_name").toString())){
            body=row.value("raw_parent_name").toString();
            auto *notice=plainLabel(tr("접근성 원문(본문 분리 미확인)"),bubble);
            notice->setObjectName("bubbleRawParentNotice");notice->setProperty("role","bubbleMeta");box->addWidget(notice);
        }
        auto *label=plainLabel(body,bubble);label->setObjectName("bubbleBody");label->setTextInteractionFlags(Qt::TextSelectableByMouse);box->addWidget(label);
        const auto preview=row.value("link_preview").toObject();
        if((readStatus.isEmpty()||readStatus=="read")&&!preview.value("title").toString().isEmpty()&&!preview.value("domain").toString().isEmpty()){
            auto *card=plainLabel(tr("링크 미리보기: ")+preview.value("title").toString()+QStringLiteral("\n")+preview.value("domain").toString(),bubble);
            card->setProperty("role","bubbleMeta");box->addWidget(card);
        }
        QString stamp=row.value("date").toString();const QString time=row.value("timestamp").toString();if(!time.isEmpty())stamp+=(stamp.isEmpty()?"":" ")+time;
        if(!conflict&&!stamp.isEmpty()) {auto *meta=plainLabel(stamp,bubble);meta->setObjectName("bubbleTimestamp");box->addWidget(meta);}
        if(direction=="outgoing"){layout->addStretch(1);layout->addWidget(bubble);}
        else if(direction=="incoming"){layout->addWidget(bubble);layout->addStretch(1);}
        else {layout->addStretch(1);layout->addWidget(bubble);layout->addStretch(1);}
        messages_->addWidget(line);
    }
    if(rows.isEmpty())messages_->addWidget(plainLabel(tr("현재 화면에 읽을 수 있는 메시지가 없습니다. 전체 대화가 비었다는 뜻은 아닙니다."),scroll_->widget()));
    QTimer::singleShot(0,this,[this]{scroll_->verticalScrollBar()->setValue(scroll_->verticalScrollBar()->maximum());});
}
void MainWindow::inputDraft(){
    if(roomReadOnly_||!input_->isEnabled())return;
    QString text;if(!normalizeMessage(composerText(compose_),&text))return;status(tr("실제 카카오톡 작성란에 동일성 검수 후 입력 중…"));
    request("POST","/v1/desktop-app/action",{{"action","draft"},{"room_id",roomId_},{"text",text}},[this,text](const ApiResult &r){
        if(!r.ok()){draftUncertain_=true;draftStatus_->setText(tr("작성란 결과 미확인. 서버 화면에서 기존 내용을 확인하기 전에는 입력/전송하지 않습니다."));fail(r,tr("작성란 입력"));return;}
        if(r.body.value("state")!="draft_verified"){draftUncertain_=true;draftStatus_->setText(tr("실제 작성란의 원문 검증 미완료. 입력 또는 전송을 반복하지 않습니다."));return;}
        verifiedDraft_=text;staged_=true;draftStatus_->setText(tr("서버에 입력한 원문 확인 완료. 아직 전송하지 않았습니다."));status(tr("작성란 입력 확인 완료"));
    });
}
bool MainWindow::rememberPending(const QString &id){
    QSettings settings;if(id.isEmpty())settings.remove(pendingKey(apiBase_));else settings.setValue(pendingKey(apiBase_),id);settings.sync();
    if(settings.status()!=QSettings::NoError)return false;
    pendingId_=id;return true;
}
void MainWindow::sendDraft(){
    if(roomReadOnly_||!send_->isEnabled())return;
    dispatchKnown_=false;const QString id=makeId();if(!rememberPending(id)){status(tr("전송 요청 기록을 저장하지 못했습니다. 전송하지 않습니다."));return;}
    draftStatus_->setText(tr("전송 확인 중. 같은 요청을 반복하지 않습니다."));
    request("POST","/v1/desktop-app/action",{{"action","send"},{"room_id",roomId_},{"request_id",id},{"text",verifiedDraft_}},[this](const ApiResult &r){
        staged_=false;verifiedDraft_.clear();compose_->clear();
        if(!r.ok()){draftUncertain_=true;fail(r,tr("전송 결과 확인"));draftStatus_->setText(tr("전송 상태 미확인. 전송 결과 확인을 눌러 조회만 하세요."));return;}
        reconcile(r.body.value("state").toString());
    });
}
void MainWindow::checkPending(){
    if(!connected_||busy_||pendingId_.isEmpty())return;
    request("GET","/v1/desktop-app/send/"+pendingId_,{},[this](const ApiResult &r){
        if(!r.ok()){fail(r,tr("전송 결과 조회"));draftStatus_->setText(tr("이전 전송 상태를 확인하지 못했습니다. 반복 전송하지 않습니다."));return;}
        reconcile(r.body.value("state").toString());
    });
}
void MainWindow::reconcile(const QString &state){
    dispatchKnown_=false;
    if(state=="outgoing_bubble_verified"){
        if(!rememberPending({})){status(tr("이전 요청 기록 정리 실패. 전송을 중단합니다."));return;}draftUncertain_=false;draftStatus_->setText(tr("새로 보낸 말풍선 확인 완료 · 수신/읽음 확인은 아님"));status(tr("실제 발신 말풍선 확인"));if(!roomId_.isEmpty())readRoom();
    }else if(state=="blocked"||state=="not_dispatched"||state=="already_present"){
        if(!rememberPending({})){status(tr("이전 요청 기록 정리 실패. 전송을 중단합니다."));return;}draftUncertain_=true;draftStatus_->setText(tr("전송되지 않았습니다. 기존 서버 작성란을 확인하기 전에는 입력하지 마세요."));status(tr("전송 차단 또는 중복 방지"));
    }else if(state=="dispatched_unconfirmed"){
        dispatchKnown_=true;draftUncertain_=true;draftStatus_->setText(tr("전송 동작 1회 실행. 실제 발신 말풍선 / 수신 확인 필요. 반복 전송하지 마세요."));status(tr("전송 실행 · 결과 미확인"));if(!roomId_.isEmpty())readRoom();
    }else {draftUncertain_=true;draftStatus_->setText(tr("전송 결과 미확인. 조회만 하세요. 자동 재시도하지 않습니다."));status(tr("전송 결과 미확인"));}
}
