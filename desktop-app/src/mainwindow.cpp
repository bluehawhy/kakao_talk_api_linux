#include "mainwindow.h"
#include "apiclient.h"
#include <QBoxLayout>
#include <QCryptographicHash>
#include <QFormLayout>
#include <QGroupBox>
#include <QJsonArray>
#include <QLabel>
#include <QLineEdit>
#include <QListWidget>
#include <QMessageBox>
#include <QPlainTextEdit>
#include <QPointer>
#include <QPushButton>
#include <QScrollArea>
#include <QScrollBar>
#include <QSettings>
#include <QRegularExpression>
#include <QSplitter>
#include <QTimer>
#include <QUrl>
#include <QUrlQuery>
#include <QUuid>

namespace {
QPushButton *button(const QString &label,const char *name,QWidget *parent) {
    auto *b=new QPushButton(label,parent); b->setObjectName(QString::fromLatin1(name)); return b;
}
QLabel *plainLabel(const QString &text,QWidget *parent=nullptr) {
    auto *l=new QLabel(text,parent); l->setTextFormat(Qt::PlainText); l->setWordWrap(true);return l;
}
QString makeId() {return QUuid::createUuid().toString(QUuid::WithoutBraces);}
bool validMessage(const QString &text){
    if(text.trimmed().isEmpty()||text.size()>512)return false;
    for(const QChar ch:text)if(ch.unicode()<32||ch.unicode()==127)return false;
    return true;
}
QString pendingKey(const QString &server) {
    return QStringLiteral("pending/")+QString::fromLatin1(QCryptographicHash::hash(server.toUtf8(),QCryptographicHash::Sha256).toHex());
}
QString safeCode(const ApiResult &r) {
    static const QRegularExpression valid(QStringLiteral("^[a-z][a-z0-9_]{0,79}$"));
    return valid.match(r.errorCode).hasMatch()?r.errorCode:QStringLiteral("network_or_response_error");
}
}
MainWindow::MainWindow(ApiClient *api,QWidget *parent):QMainWindow(parent),api_(api) {
    setWindowTitle(tr("카카오톡 서버 채팅"));resize(1120,760);
    auto *central=new QWidget(this);setCentralWidget(central);
    auto *root=new QVBoxLayout(central);root->setContentsMargins(16,14,16,14);root->setSpacing(12);
    auto *heading=plainLabel(tr("카카오톡 서버 채팅"),central);
    heading->setStyleSheet(QStringLiteral("font-size:24px;font-weight:700;color:#232323;"));root->addWidget(heading);
    auto *serverGroup=new QGroupBox(tr("서버 연결"),central);auto *serverForm=new QFormLayout(serverGroup);
    server_=new QLineEdit(QStringLiteral("https://api.bluewaikiki.top/kakao_talk"),serverGroup);server_->setObjectName("serverUrl");
    deviceCode_=new QLineEdit(serverGroup);deviceCode_->setObjectName("deviceCode");deviceCode_->setEchoMode(QLineEdit::Password);deviceCode_->setMaxLength(128);
    enroll_=button(tr("기기 등록"),"enrollDevice",serverGroup);
    serverForm->addRow(tr("HTTPS API"),server_);serverForm->addRow(tr("일회용 등록 코드"),deviceCode_);serverForm->addRow(enroll_);deviceStatus_=plainLabel(tr("기기 등록 필요"),serverGroup);deviceStatus_->setObjectName("deviceStatus");serverForm->addRow(deviceStatus_);
    auto *serverButtons=new QHBoxLayout;registerDevice_=button(tr("기기 등록 안내"),"registerDevice",serverGroup);connect_=button(tr("서버 연결"),"connectServer",serverGroup);disconnect_=button(tr("연결 해제"),"disconnectServer",serverGroup);
    forgetDevice_=button(tr("로컬 등록 해제"),"forgetDevice",serverGroup);serverButtons->addWidget(registerDevice_);serverButtons->addWidget(forgetDevice_);serverButtons->addStretch();serverButtons->addWidget(connect_);serverButtons->addWidget(disconnect_);serverForm->addRow(serverButtons);
    serverForm->addRow(plainLabel(tr("서버 터미널에서 관리자가 발급한 일회용 코드를 입력해 기기를 등록하세요. 개발자 화면 인증은 필요하지 않습니다."),serverGroup));root->addWidget(serverGroup);
    auto *loginGroup=new QGroupBox(tr("카카오톡 설치 및 로그인"),central);auto *loginForm=new QFormLayout(loginGroup);
    installation_=plainLabel(tr("서버 연결 후 설치 상태를 확인합니다."),loginGroup);installation_->setObjectName("installationStatus");
    account_=new QLineEdit(loginGroup);account_->setObjectName("kakaoAccount");account_->setMaxLength(254);
    password_=new QLineEdit(loginGroup);password_->setObjectName("kakaoPassword");password_->setEchoMode(QLineEdit::Password);password_->setMaxLength(256);
    loginForm->addRow(installation_);accountLabel_=plainLabel(tr("아이디"),loginGroup);passwordLabel_=plainLabel(tr("비밀번호"),loginGroup);loginForm->addRow(accountLabel_,account_);loginForm->addRow(passwordLabel_,password_);
    auto *loginButtons=new QHBoxLayout;refreshInstall_=button(tr("설치 상태 조회"),"refreshInstallation",loginGroup);login_=button(tr("로그인"),"kakaoLogin",loginGroup);kakaoLogout_=button(tr("카카오톡 로그아웃 (UIA 미검증)"),"kakaoLogout",loginGroup);kakaoLogout_->setEnabled(false);kakaoLogout_->setToolTip(tr("실제 카카오톡 계정 로그아웃 동작은 아직 확인하지 못해 비활성화했습니다."));cancelLogin_=button(tr("설치 후 로그인 취소"),"cancelLogin",loginGroup);loginButtons->addWidget(refreshInstall_);loginButtons->addStretch();loginButtons->addWidget(cancelLogin_);loginButtons->addWidget(login_);loginButtons->addWidget(kakaoLogout_);loginForm->addRow(loginButtons);root->addWidget(loginGroup);
    auto *split=new QSplitter(Qt::Horizontal,central);root->addWidget(split,1);
    auto *sidebar=new QWidget(split);auto *side=new QVBoxLayout(sidebar);side->setContentsMargins(0,0,10,0);
    refreshRooms_=button(tr("최근 채팅 새로고침"),"refreshRooms",sidebar);side->addWidget(refreshRooms_);
    side->addWidget(plainLabel(tr("즐겨찾기 · 등록 기기별 보존"),sidebar));
    favorites_=new QListWidget(sidebar);favorites_->setObjectName("favoriteRooms");side->addWidget(favorites_,1);
    side->addWidget(plainLabel(tr("최근 채팅 5개"),sidebar));
    recent_=new QListWidget(sidebar);recent_->setObjectName("recentRooms");side->addWidget(recent_,2);
    favorite_=button(tr("선택한 항목 즐겨찾기 변경"),"toggleFavorite",sidebar);side->addWidget(favorite_);
    rebind_=button(tr("즐겨찾기 재연결"),"rebindFavorite",sidebar);side->addWidget(rebind_);
    auto *chat=new QWidget(split);auto *chatLayout=new QVBoxLayout(chat);chatLayout->setContentsMargins(0,0,0,0);
    auto *header=new QHBoxLayout;roomTitle_=plainLabel(tr("채팅방을 선택해 주세요."),chat);roomTitle_->setObjectName("roomTitle");roomTitle_->setStyleSheet(QStringLiteral("font-weight:700;font-size:18px;"));header->addWidget(roomTitle_,1);
    refreshMessages_=button(tr("대화 새로고침"),"refreshMessages",chat);header->addWidget(refreshMessages_);chatLayout->addLayout(header);
    scroll_=new QScrollArea(chat);scroll_->setObjectName("messageScroll");scroll_->setWidgetResizable(true);
    auto *contents=new QWidget(scroll_);contents->setObjectName("messages");messages_=new QVBoxLayout(contents);messages_->setAlignment(Qt::AlignTop);messages_->setSpacing(10);scroll_->setWidget(contents);chatLayout->addWidget(scroll_,1);
    draftStatus_=plainLabel(tr("먼저 메시지를 입력하고 서버 작성란 확인 후 전송하세요."),chat);draftStatus_->setObjectName("draftStatus");chatLayout->addWidget(draftStatus_);
    compose_=new QPlainTextEdit(chat);compose_->setObjectName("composeMessage");compose_->setPlaceholderText(tr("한 줄 메시지 (최대 512자 · 줄바꿈 미지원)"));compose_->setMaximumHeight(100);chatLayout->addWidget(compose_);
    auto *actions=new QHBoxLayout;pending_=button(tr("전송 결과 확인"),"checkPending",chat);input_=button(tr("작성란 입력 확인"),"inputDraft",chat);send_=button(tr("전송"),"sendMessage",chat);send_->setStyleSheet(QStringLiteral("background:#FEE500;color:#292000;font-weight:700;border:1px solid #D8C300;border-radius:5px;padding:7px 24px;"));resolve_=button(tr("카카오톡에서 직접 확인 완료"),"resolveDraft",chat);actions->addWidget(pending_);actions->addWidget(resolve_);actions->addStretch();actions->addWidget(input_);actions->addWidget(send_);chatLayout->addLayout(actions);
    split->setStretchFactor(0,0);split->setStretchFactor(1,1);split->setSizes({250,780});
    status_=plainLabel(tr("연결 대기"),central);status_->setObjectName("connectionStatus");status_->setStyleSheet(QStringLiteral("background:#f1f3f5;padding:9px;border-radius:5px;"));root->addWidget(status_);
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
    connect(login_,&QPushButton::clicked,this,&MainWindow::installOrLogin);
    connect(cancelLogin_,&QPushButton::clicked,this,[this]{clearLoginFlow();installationTimer_->stop();status(tr("자동 로그인 예약을 취소했습니다. 진행 중 설치 작업은 서버에서 계속될 수 있습니다."));updateControls();});
    connect(refreshRooms_,&QPushButton::clicked,this,&MainWindow::refreshRooms);
    connect(recent_,&QListWidget::itemClicked,this,[this](QListWidgetItem *item){favorites_->clearSelection();chooseRoom(item);updateControls();});
    connect(favorites_,&QListWidget::itemClicked,this,[this](QListWidgetItem *item){recent_->clearSelection();chooseRoom(item);updateControls();});
    connect(favorite_,&QPushButton::clicked,this,&MainWindow::toggleFavorite);
    connect(rebind_,&QPushButton::clicked,this,&MainWindow::rebindFavorite);
    connect(refreshMessages_,&QPushButton::clicked,this,&MainWindow::readRoom);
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
    loginDeadline_=new QTimer(this);loginDeadline_->setSingleShot(true);loginDeadline_->setInterval(600000);
    connect(loginDeadline_,&QTimer::timeout,this,[this]{clearLoginFlow();installationTimer_->stop();status(tr("설치 후 로그인 대기 시간이 끝나 인증 정보를 지웠습니다. 다시 입력하세요."));updateControls();});
    connect(installationTimer_,&QTimer::timeout,this,[this]{if(connected_&&!busy_)refreshInstallation();});
    const QUrl defaultUrl(server_->text());
    apiBase_=defaultUrl.adjusted(QUrl::StripTrailingSlash).toString(QUrl::FullyEncoded);
    api_->setBaseUrl(defaultUrl);
    if(api_->restoreDeviceToken())status(tr("저장된 기기 등록 정보를 불러왔습니다. 서버 연결을 누르세요."));
    updateControls();
}
MainWindow::~MainWindow(){clearLoginFlow();}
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
    if(loginFlow_){clearLoginFlow();installationTimer_->stop();}
    const QString explanation = code=="app_clear_chat_search"?tr("카카오톡 채팅 검색란을 비운 뒤 다시 조회하세요."):code=="app_recent_unverified"?tr("최근 채팅 목록을 정확히 확인하지 못했습니다."):code=="app_device_grant_invalid"?tr("기기 등록이 만료되었거나 취소되었습니다. 새 코드를 발급받으세요."):QString();
    status(context+tr(" 실패: ")+code+(explanation.isEmpty()?QString():QStringLiteral(" · ")+explanation));
    if(r.status==401 && !connected_ && code.startsWith("app_device_")){api_->reset();}
    if(r.status==401 && connected_){
        connected_=false;if(code.startsWith("viewer_")||code.startsWith("app_session_")||code.startsWith("app_viewer_"))api_->setViewerToken({});else api_->reset();installationTimer_->stop();
        resetRoom();recent_->clear();favorites_->clear();clientReady_=accountLoggedIn_=false;wineInstall_=kakaoInstall_=startAvailable_=false;account_->clear();password_->clear();
        status(tr("서버 인증이 만료되었습니다. 다시 연결하세요. 미확인 전송은 자동 재시도하지 않습니다."));
    }
}
void MainWindow::updateControls(){
    const bool active=connected_&&!busy_;
    const bool protectedDraft=staged_||draftUncertain_||!pendingId_.isEmpty();
    const bool enrolled=api_->hasDeviceToken();
    server_->setEnabled(!connected_&&!busy_&&!enrolled);deviceCode_->setEnabled(!connected_&&!busy_&&!enrolled);
    enroll_->setEnabled(!connected_&&!busy_&&!enrolled);connect_->setEnabled(!connected_&&!busy_&&enrolled);
    deviceStatus_->setText(enrolled?(api_->devicePersisted()?tr("기기 등록됨 · 이 기기의 보안 저장소에 보존"):tr("기기 등록됨 · 이번 앱 실행 동안만 보존")):tr("기기 등록 필요"));
    disconnect_->setEnabled(active);registerDevice_->setEnabled(!busy_);forgetDevice_->setEnabled(!connected_&&!busy_&&enrolled);
    account_->setVisible(!accountLoggedIn_);accountLabel_->setVisible(!accountLoggedIn_);password_->setVisible(!accountLoggedIn_);passwordLabel_->setVisible(!accountLoggedIn_);
    account_->setEnabled(active&&!loginFlow_&&!protectedDraft&&!accountLoggedIn_);
    password_->setEnabled(active&&!loginFlow_&&!protectedDraft&&!accountLoggedIn_);
    refreshInstall_->setEnabled(active&&!protectedDraft);
    login_->setVisible(!accountLoggedIn_);login_->setEnabled(active&&!loginFlow_&&!protectedDraft&&!accountLoggedIn_);
    login_->setText(clientReady_?tr("로그인"):tr("설치 / 실행 후 로그인"));
    kakaoLogout_->setVisible(accountLoggedIn_);kakaoLogout_->setEnabled(false);
    cancelLogin_->setVisible(loginFlow_);cancelLogin_->setEnabled(active&&loginFlow_);
    const bool roomNavigation=active&&!protectedDraft&&!loginFlow_&&compose_->toPlainText().isEmpty();
    refreshRooms_->setEnabled(roomNavigation&&clientReady_);
    recent_->setEnabled(roomNavigation);favorites_->setEnabled(roomNavigation);
    auto selected=recent_->selectedItems();if(selected.isEmpty())selected=favorites_->selectedItems();
    const auto selectedRow=selected.size()==1?selected.first()->data(Qt::UserRole).toJsonObject():QJsonObject();
    const bool canChange=!selectedRow.isEmpty()&&(selectedRow.value("favorite").toBool()||selectedRow.value("can_open").toBool());
    favorite_->setEnabled(roomNavigation&&canChange);
    favorite_->setText(selectedRow.value("favorite").toBool()?tr("즐겨찾기 제거"):tr("즐겨찾기 추가"));
    rebind_->setEnabled(roomNavigation&&!rebindCandidate().isEmpty());
    refreshMessages_->setEnabled(active&&!loginFlow_&&!roomId_.isEmpty());
    compose_->setEnabled(active&&!loginFlow_&&!roomId_.isEmpty()&&!protectedDraft);
    const auto text=compose_->toPlainText();
    input_->setEnabled(active&&!loginFlow_&&!roomId_.isEmpty()&&!protectedDraft&&!text.trimmed().isEmpty()&&validMessage(text));
    send_->setEnabled(active&&!roomId_.isEmpty()&&staged_&&!draftUncertain_&&pendingId_.isEmpty()&&compose_->toPlainText()==verifiedDraft_);
    pending_->setEnabled(active&&!pendingId_.isEmpty());
    resolve_->setEnabled(active&&draftUncertain_&&(pendingId_.isEmpty()||dispatchKnown_));
    if(!protectedDraft&&!text.isEmpty()&&!validMessage(text))draftStatus_->setText(tr("현재 한 줄 텍스트만 지원합니다. 512자 이하이며 줄바꿈/제어문자는 입력할 수 없습니다."));
    else if(!protectedDraft&&!text.isEmpty())draftStatus_->setText(tr("먼저 메시지를 입력하고 서버 작성란 확인 후 전송하세요."));
}
void MainWindow::resetRoom(){dispatchKnown_=false;roomId_.clear();roomName_.clear();openedRowId_.clear();staged_=draftUncertain_=false;verifiedDraft_.clear();compose_->clear();clearMessages();roomTitle_->setText(tr("채팅방을 선택해 주세요."));draftStatus_->setText(tr("먼저 메시지를 입력하고 서버 작성란 확인 후 전송하세요."));}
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
        api_->setViewerToken(token.toUtf8());connected_=true;status(tr("등록 기기 서버 연결 완료. 설치 상태 확인 중…"));refreshInstallation();
    });
}
void MainWindow::disconnectServer(){
    if(!connected_||busy_)return;
    if(staged_||draftUncertain_) if(QMessageBox::question(this,tr("연결 해제"),tr("서버 작성란에 미전송 내용이 남아 있을 수 있습니다. 자동 삭제하지 않습니다. 연결을 해제할까요?"))!=QMessageBox::Yes)return;
    clearLoginFlow();
    installationTimer_->stop();
    request("POST","/v1/desktop-app/session/logout",{},[this](const ApiResult &){
        api_->setViewerToken({});connected_=clientReady_=accountLoggedIn_=loginSubmitted_=wineInstall_=kakaoInstall_=startAvailable_=false;installationTimer_->stop();
        resetRoom();recent_->clear();favorites_->clear();account_->clear();password_->clear();
        installation_->setText(tr("서버 연결 후 설치 상태를 확인합니다."));status(tr("앱 서버 연결 해제 · 카카오톡 계정 로그아웃은 하지 않았습니다. 미확인 전송 기록은 보존됩니다."));
    });
}
void MainWindow::refreshInstallation(){
    if(!connected_||busy_)return;
    request("GET","/v1/desktop-app/status",{},[this](const ApiResult &r){
        if(!r.ok()){installationTimer_->stop();fail(r,tr("설치 상태 조회"));return;}
        auto data=r.body.value("installation").toObject();clientReady_=data.value("client_ready").toBool();accountLoggedIn_=clientReady_&&r.body.value("account_state").toString()=="logged_in";
        if(accountLoggedIn_){account_->clear();password_->clear();}wineInstall_=data.value("wine_install_available").toBool();kakaoInstall_=data.value("kakao_install_available").toBool();
        const auto stage=data.value("stage").toString();startAvailable_=data.value("package_installed").toBool()&&!clientReady_&&(stage=="installed_client_stopped"||stage=="installed_launch_timed_out");
        installation_->setText(data.value("label").toString(tr("설치 상태 미확인"))+ (clientReady_?(accountLoggedIn_?tr(" · 로그인 확인"):tr(" · 실행 확인 (로그인 미확인)")):QString()));
        if(loginFlow_){
            if(accountLoggedIn_){clearLoginFlow();installationTimer_->stop();status(tr("이미 로그인되어 있어 인증 정보를 지웠습니다."));return;}
            if(data.value("result").toString()=="failed"&&(wineRequested_||kakaoRequested_||startRequested_)){
                clearLoginFlow();installationTimer_->stop();status(tr("설치 또는 실행 실패. 인증 정보를 지웠습니다. 상태를 확인하고 다시 로그인하세요."));return;
            }
            advanceLoginFlow();return;
        }
        if(clientReady_||wineInstall_||kakaoInstall_||startAvailable_||data.value("result").toString()=="failed")installationTimer_->stop();
        else if(!installationTimer_->isActive())installationTimer_->start();
        if(accountLoggedIn_)status(tr("카카오톡 로그인 상태를 확인했어요. 최근 채팅 목록을 조회하세요."));
        else if(clientReady_&&!loginSubmitted_)status(tr("카카오톡 실행 확인. 기존 로그인 상태라면 최근 채팅을 조회하고, 아니면 로그인하세요."));
        else if(startAvailable_)status(tr("설치된 카카오톡이 중지되어 있습니다. 실행 버튼을 눌러 주세요."));
        else if(!clientReady_&&(wineInstall_||kakaoInstall_))status(tr("서버 설치가 필요합니다. 설치 시작을 눌러 주세요."));
    });
}
void MainWindow::clearLoginFlow(){
    loginFlow_=wineRequested_=kakaoRequested_=startRequested_=false;
    loginDeadline_->stop();
    pendingAccount_.fill(QChar(0));pendingAccount_.clear();
    pendingPassword_.fill(QChar(0));pendingPassword_.clear();
}
void MainWindow::installOrLogin(){
    if(!connected_||busy_||accountLoggedIn_||loginFlow_)return;
    if(account_->text().trimmed().isEmpty()||password_->text().isEmpty()){status(tr("카카오톡 아이디와 비밀번호를 입력하세요."));return;}
    if(!clientReady_&&QMessageBox::question(this,tr("서버 설치 / 실행 후 로그인"),tr("필요한 서버 설치 및 실행 작업을 각 한 번씩 요청합니다. 로그인 정보는 이 앱 메모리에 최대 10분만 보관하고, 연결이 끊기면 지웁니다. 계속할까요?"))!=QMessageBox::Yes)return;
    pendingAccount_=account_->text();pendingPassword_=password_->text();password_->clear();account_->clear();
    loginFlow_=true;wineRequested_=kakaoRequested_=startRequested_=false;loginDeadline_->start();
    status(tr("서버 상태 확인 및 로그인 준비 중…"));refreshInstallation();
}
void MainWindow::advanceLoginFlow(){
    if(!loginFlow_||busy_||!connected_)return;
    if(clientReady_){
        const QJsonObject body{{"username",pendingAccount_},{"password",pendingPassword_}};
        clearLoginFlow();installationTimer_->stop();status(tr("로그인 폼 확인 및 제출 중…"));
        request("POST","/v1/desktop-app/kakao/login",body,[this](const ApiResult &r){
            if(!r.ok()){fail(r,tr("카카오톡 로그인"));return;}
            if(r.body.value("state")!="submitted_unconfirmed"){status(tr("로그인 제출 결과를 확인하지 못했습니다. 중복 요청하지 말고 상태를 조회하세요."));return;}
            loginSubmitted_=true;status(tr("로그인 버튼 제출 결과입니다. 모바일 인증이 필요할 수 있습니다. 인증 완료 후 상태를 조회하세요."));
        });return;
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
        if(!loginFlow_)return;
        status(tr("설치 / 실행 요청 접수. 완료될 때까지 상태만 확인합니다."));
        if(!installationTimer_->isActive())installationTimer_->start();
    });
}
void MainWindow::refreshRooms(){
    if(!connected_||busy_||loginFlow_||staged_||draftUncertain_||!pendingId_.isEmpty()||!compose_->toPlainText().isEmpty())return;
    resetRoom();recent_->clear();favorites_->clear();
    request("GET","/v1/desktop-app/rooms",{},[this](const ApiResult &r){
        if(!r.ok()){fail(r,tr("채팅 목록 조회"));return;}
        if(r.body.value("state")!="recent"){status(tr("채팅 목록을 검증하지 못했어요."));return;}
        const auto populate=[](QListWidget *list,const QJsonArray &rows,int max){
            for(int i=0;i<rows.size()&&i<max;i++){
                const auto row=rows.at(i).toObject();const QString id=row.value("id").toString();if(id.isEmpty())continue;
                QString label=row.value("label").toString(row.value("name").toString());
                if(!row.value("can_open").toBool())label+=QObject::tr(" · 재확인 필요");
                else if(row.value("favorite").toBool())label=QStringLiteral("★ ")+label;
                auto *item=new QListWidgetItem(label,list);item->setData(Qt::UserRole,row);
            }
        };
        populate(recent_,r.body.value("rooms").toArray(),5);populate(favorites_,r.body.value("favorites").toArray(),20);
        status(r.body.value("list_state").toString()=="unverified"?tr("최근 목록을 확인하지 못했습니다. 저장된 즐겨찾기는 재확인 필요로 표시합니다."):tr("최근 채팅 목록 확인. 항목을 선택하면 채팅방이 열립니다."));
    });
}
void MainWindow::chooseRoom(QListWidgetItem *item){
    if(!connected_||busy_||loginFlow_||!item||staged_||draftUncertain_||!pendingId_.isEmpty())return;
    auto row=item->data(Qt::UserRole).toJsonObject();
    const auto rowId=row.value("id").toString();
    if(rowId.isEmpty()||rowId==openedRowId_)return; // 같은 항목의 재클릭/더블클릭은 다시 열지 않음
    if(!compose_->toPlainText().isEmpty()){status(tr("작성 중인 내용이 있습니다. 먼저 내용을 확인하고 비운 후 채팅방을 선택하세요."));return;}
    if(!row.value("can_open").toBool()){status(tr("채팅방의 동일성을 확인할 수 없어 열지 않습니다. 오래된 즐겨찾기는 최근 목록을 확인하고 재연결하세요."));return;}
    resetRoom();openedRowId_=rowId;status(tr("선택한 채팅방의 동일성 확인 중…"));
    request("POST","/v1/desktop-app/rooms",{{"action","open"},{"id",row.value("id")}},[this](const ApiResult &r){
        if(!r.ok()){fail(r,tr("채팅방 열기"));return;}
        if(r.body.value("state")!="opened"||r.body.value("room_id").toString().isEmpty()||r.body.value("name").toString().isEmpty()){status(tr("채팅방 식별값 미확인. 작업을 중단합니다."));return;}
        roomId_=r.body.value("room_id").toString();roomName_=r.body.value("name").toString();roomTitle_->setText(roomName_);readRoom();
    });
}
void MainWindow::toggleFavorite(){
    if(!favorite_->isEnabled())return;
    auto selected=recent_->selectedItems();const bool fromRecent=!selected.isEmpty();if(!fromRecent)selected=favorites_->selectedItems();
    if(selected.size()!=1||busy_)return;
    auto row=selected.first()->data(Qt::UserRole).toJsonObject();
    const bool remove=row.value("favorite").toBool();
    const QString id=(remove&&fromRecent?row.value("favorite_id"):row.value("id")).toString();
    if(id.isEmpty()){status(tr("즐겨찾기 식별값을 확인하지 못했습니다. 목록을 새로고침하세요."));return;}
    const QString action=remove?QStringLiteral("unfavorite"):QStringLiteral("favorite");
    request("POST","/v1/desktop-app/rooms",{{"action",action},{"id",id}},[this](const ApiResult &r){
        if(!r.ok()){fail(r,tr("즐겨찾기 변경"));return;}refreshRooms();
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
    if(!rebind_->isEnabled())return;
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
    confirm.setInformativeText(tr("기존 즐겨찾기: ")+favorite.value("label").toString(favorite.value("name").toString())+
        QStringLiteral("\n")+tr("현재 최근 채팅: ")+candidate.value("label").toString(candidate.value("name").toString()));
    confirm.setDefaultButton(QMessageBox::No);
    if(confirm.exec()!=QMessageBox::Yes)return;
    request("POST","/v1/desktop-app/rooms",{{"action","rebind"},{"id",rowId},{"favorite_id",favoriteId}},[this](const ApiResult &r){
        if(!r.ok()){fail(r,tr("즐겨찾기 재연결"));return;}refreshRooms();
    });
}
QString MainWindow::roomPath()const {return QStringLiteral("/v1/desktop-app/room?room_id=")+QString::fromLatin1(QUrl::toPercentEncoding(roomId_));}
void MainWindow::readRoom(){
    if(!connected_||busy_||roomId_.isEmpty())return;
    request("GET",roomPath(),{},[this](const ApiResult &r){
        if(!r.ok()){clearMessages();if(staged_){staged_=false;draftUncertain_=true;}fail(r,tr("채팅방 읽기"));return;}
        if(r.body.value("room_id").toString()!=roomId_||r.body.value("name").toString()!=roomName_){clearMessages();staged_=false;draftUncertain_=true;status(tr("채팅방이 바뀌었거나 확인되지 않습니다. 전송하지 않습니다."));return;}
        renderMessages(r.body);status(tr("현재 화면에 보이는 메시지만 표시합니다. 읽지 못한 항목이 있을 수 있습니다."));
    });
}
void MainWindow::clearMessages(){while(auto *item=messages_->takeAt(0)){if(item->widget())delete item->widget();delete item;}}
void MainWindow::renderMessages(const QJsonObject &data){
    clearMessages();
    const auto rows=data.value("messages").toArray();
    for(const auto &value:rows){
        auto row=value.toObject();const auto direction=row.value("direction").toString();
        auto *line=new QWidget(scroll_->widget());auto *layout=new QHBoxLayout(line);layout->setContentsMargins(4,0,4,0);
        auto *bubble=new QWidget(line);bubble->setObjectName(direction=="outgoing"?"outgoingBubble":direction=="incoming"?"incomingBubble":"unknownBubble");
        bubble->setMaximumWidth(560);bubble->setStyleSheet(direction=="outgoing"?"QWidget#outgoingBubble{background:#FEE500;border-radius:10px;}":direction=="incoming"?"QWidget#incomingBubble{background:#fff;border:1px solid #d7dde4;border-radius:10px;}":"QWidget#unknownBubble{background:#edf0f3;border-radius:10px;}");
        auto *box=new QVBoxLayout(bubble);box->setContentsMargins(12,8,12,8);box->setSpacing(5);
        auto *directionLabel=plainLabel(direction=="outgoing"?tr("나"):direction=="incoming"?tr("상대방"):tr("방향 미확인"),bubble);directionLabel->setStyleSheet("font-size:11px;color:#444;");box->addWidget(directionLabel);
        auto body=row.value("body").toString(row.value("text").toString());
        const auto readStatus=row.value("status").toString();
        if(body.isEmpty()||(!readStatus.isEmpty()&&readStatus!="read"))body=tr("본문을 확인하지 못했어요.");
        auto *label=plainLabel(body,bubble);label->setObjectName("bubbleBody");label->setTextInteractionFlags(Qt::TextSelectableByMouse);box->addWidget(label);
        const auto preview=row.value("link_preview").toObject();
        if((readStatus.isEmpty()||readStatus=="read")&&!preview.value("title").toString().isEmpty()&&!preview.value("domain").toString().isEmpty()){
            auto *card=plainLabel(tr("링크 미리보기: ")+preview.value("title").toString()+QStringLiteral("\n")+preview.value("domain").toString(),bubble);
            card->setStyleSheet("font-size:11px;color:#555;");box->addWidget(card);
        }
        QString stamp=row.value("date").toString();const QString time=row.value("timestamp").toString();if(!time.isEmpty())stamp+=(stamp.isEmpty()?"":" ")+time;
        if(!stamp.isEmpty()) {auto *meta=plainLabel(stamp,bubble);meta->setObjectName("bubbleTimestamp");meta->setStyleSheet("font-size:11px;color:#555;");box->addWidget(meta);}
        if(direction=="outgoing"){layout->addStretch(1);layout->addWidget(bubble);}
        else if(direction=="incoming"){layout->addWidget(bubble);layout->addStretch(1);}
        else {layout->addStretch(1);layout->addWidget(bubble);layout->addStretch(1);}
        messages_->addWidget(line);
    }
    if(rows.isEmpty())messages_->addWidget(plainLabel(tr("현재 화면에 읽을 수 있는 메시지가 없습니다. 전체 대화가 비었다는 뜻은 아닙니다."),scroll_->widget()));
    QTimer::singleShot(0,this,[this]{scroll_->verticalScrollBar()->setValue(scroll_->verticalScrollBar()->maximum());});
}
void MainWindow::inputDraft(){
    if(!input_->isEnabled())return;
    const QString text=compose_->toPlainText();if(!validMessage(text))return;status(tr("실제 카카오톡 작성란에 동일성 검수 후 입력 중…"));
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
    if(!send_->isEnabled())return;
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
