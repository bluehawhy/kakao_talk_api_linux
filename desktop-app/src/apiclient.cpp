#include "apiclient.h"
#include <QCryptographicHash>
#include <QJsonDocument>
#include <QNetworkReply>
#include <QNetworkRequest>
#include <QRegularExpression>
#include <QSettings>
#include <QTimer>
#include <memory>
#include <algorithm>
#ifdef Q_OS_WIN
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <wincrypt.h>
#endif

namespace {
constexpr qsizetype MaxResponse=2*1024*1024;
bool safeToken(const QByteArray &v) {
    return v.size()<=512 && std::all_of(v.begin(),v.end(),[](char c){
        return (c>='a'&&c<='z')||(c>='A'&&c<='Z')||(c>='0'&&c<='9')||c=='_'||c=='-';
    });
}
bool secureBase(const QUrl &url) {
    return url.isValid()&&url.scheme()=="https"&&!url.host().isEmpty()&&url.userInfo().isEmpty()&&
        !url.hasQuery()&&!url.hasFragment()&&!url.path().contains("..")&&!url.path().contains('\\');
}
bool validPath(const QUrl &path,const QString &method) {
    if(!path.isRelative()||path.hasFragment()||!path.authority().isEmpty()||
       !path.path().startsWith("/v1/desktop-app/")||path.path().contains("..")||path.path().contains('\\'))return false;
    const QString p=path.path().mid(QStringLiteral("/v1/desktop-app/").size());
    if(method=="GET") {
        if(p=="room")return path.hasQuery();
        if(p=="rooms"&&path.hasQuery())return path.query()=="foreground_only=true";
        const bool id=QRegularExpression(QStringLiteral("^send/[0-9a-fA-F-]{36}$")).match(p).hasMatch();
        return !path.hasQuery()&&(id||p=="status"||p=="lifecycle");
    }
    return method=="POST"&&!path.hasQuery()&&
        (p=="enroll"||p=="session"||p=="session/logout"||p=="rooms"||p=="rooms/refresh"||p=="action"||p=="lifecycle"||
         p=="wine/install"||p=="kakao/install");
}
ApiResult failure(const QString &code){ApiResult r;r.errorCode=code;return r;}
#ifdef Q_OS_WIN
QByteArray protectedBytes(const QByteArray &bytes,const QByteArray &entropy,bool encrypt){
    if(bytes.isEmpty()||bytes.size()>4096)return {};
    DATA_BLOB input{static_cast<DWORD>(bytes.size()),reinterpret_cast<BYTE*>(const_cast<char*>(bytes.constData()))};
    DATA_BLOB binding{static_cast<DWORD>(entropy.size()),reinterpret_cast<BYTE*>(const_cast<char*>(entropy.constData()))};
    DATA_BLOB output{};
    const BOOL ok=encrypt?CryptProtectData(&input,L"KakaoDesktop device",&binding,nullptr,nullptr,CRYPTPROTECT_UI_FORBIDDEN,&output)
                         :CryptUnprotectData(&input,nullptr,&binding,nullptr,nullptr,CRYPTPROTECT_UI_FORBIDDEN,&output);
    if(!ok)return {};
    const QByteArray result(reinterpret_cast<const char*>(output.pbData),static_cast<qsizetype>(output.cbData));
    SecureZeroMemory(output.pbData,output.cbData);
    LocalFree(output.pbData);
    return result;
}
#endif
}
ApiClient::ApiClient(QObject *parent):QObject(parent),network_(this){}
void ApiClient::setBaseUrl(const QUrl &value){
    const auto url=value.adjusted(QUrl::StripTrailingSlash);
    if(base_==url)return;
    ++authGeneration_;device_.clear();viewer_.clear();persisted_=false;
    base_=secureBase(url)?url:QUrl();
}
bool ApiClient::hasViewerToken() const{return !viewer_.isEmpty();}
bool ApiClient::hasDeviceToken() const{return !device_.isEmpty();}
void ApiClient::setViewerToken(const QByteArray &token){const auto next=safeToken(token)?token:QByteArray();if(next!=viewer_)++authGeneration_;viewer_=next;}
void ApiClient::setDeviceToken(const QByteArray &token){
    ++authGeneration_;device_=safeToken(token)?token:QByteArray();
    viewer_.clear();persisted_=storeDeviceToken();
}
QString ApiClient::storageKey() const{
    if(!secureBase(base_))return {};
    const auto hash=QCryptographicHash::hash(base_.toEncoded(),QCryptographicHash::Sha256).toHex();
    return QStringLiteral("registeredDevice/")+QString::fromLatin1(hash);
}
bool ApiClient::storeDeviceToken(){
#ifdef Q_OS_WIN
    const auto key=storageKey();
    if(key.isEmpty()||device_.size()!=43||!safeToken(device_))return false;
    const auto encrypted=protectedBytes(device_,base_.toEncoded(),true);
    if(encrypted.isEmpty())return false;
    QSettings settings;settings.setValue(key,encrypted);settings.sync();
    return settings.status()==QSettings::NoError;
#else
    return false; // no plaintext fallback, registration is memory-only
#endif
}
bool ApiClient::restoreDeviceToken(){
#ifdef Q_OS_WIN
    const auto key=storageKey();if(key.isEmpty())return false;
    QSettings settings;const auto encrypted=settings.value(key).toByteArray();
    const auto plain=protectedBytes(encrypted,base_.toEncoded(),false);
    if(plain.size()!=43||!safeToken(plain))return false;
    ++authGeneration_;device_=plain;viewer_.clear();persisted_=true;return true;
#else
    return false;
#endif
}
void ApiClient::reset(){
    ++authGeneration_;viewer_.clear();device_.clear();persisted_=false;
#ifdef Q_OS_WIN
    const auto key=storageKey();
    if(!key.isEmpty()){QSettings settings;settings.remove(key);settings.sync();}
#endif
}
void ApiClient::request(const QString &method,const QString &path,const QJsonObject &body,
                        std::function<void(ApiResult)> done){
    const QUrl relative(path,QUrl::StrictMode);
    if(!secureBase(base_)||!validPath(relative,method)){
        done(failure("invalid_api_url"));return;
    }
    const auto endpoint=relative.path();
    const bool isEnroll=endpoint=="/v1/desktop-app/enroll",isSession=endpoint=="/v1/desktop-app/session";
    if(!isEnroll&&!hasDeviceToken()){done(failure("app_device_grant_required"));return;}
    if(!isEnroll&&!isSession&&!hasViewerToken()){done(failure("app_viewer_session_expired"));return;}
    QUrl target=base_;target.setPath(base_.path()+relative.path());target.setQuery(relative.query());
    QNetworkRequest req(target);
    req.setRawHeader("Accept","application/json");
    req.setRawHeader("Cache-Control","no-store");
    req.setAttribute(QNetworkRequest::RedirectPolicyAttribute,QNetworkRequest::ManualRedirectPolicy);
    req.setAttribute(QNetworkRequest::CacheLoadControlAttribute,QNetworkRequest::AlwaysNetwork);
    req.setAttribute(QNetworkRequest::CacheSaveControlAttribute,false);
    req.setAttribute(QNetworkRequest::CookieLoadControlAttribute,QNetworkRequest::Manual);
    req.setAttribute(QNetworkRequest::CookieSaveControlAttribute,QNetworkRequest::Manual);
    req.setAttribute(QNetworkRequest::AuthenticationReuseAttribute,QNetworkRequest::Manual);
    if(!isEnroll)req.setRawHeader("X-Kakao-Device-Authorization","Bearer "+device_);
    if(!isEnroll&&!isSession)req.setRawHeader("Authorization","Bearer "+viewer_);
    QNetworkReply *reply=nullptr;
    if(method=="GET")reply=network_.get(req);
    else{
        req.setHeader(QNetworkRequest::ContentTypeHeader,QStringLiteral("application/json"));
        reply=network_.post(req,QJsonDocument(body).toJson(QJsonDocument::Compact));
    }
    auto bytes=std::make_shared<QByteArray>();
    auto tooLarge=std::make_shared<bool>(false);
    auto timedOut=std::make_shared<bool>(false);
    auto *timer=new QTimer(reply);timer->setSingleShot(true);
    connect(timer,&QTimer::timeout,reply,[reply,timedOut]{*timedOut=true;reply->abort();});
    connect(reply,&QNetworkReply::readyRead,reply,[reply,bytes,tooLarge]{
        if(reply->bytesAvailable()>MaxResponse-bytes->size()){*tooLarge=true;reply->abort();return;}
        bytes->append(reply->readAll());
    });
    connect(reply,&QNetworkReply::finished,this,[reply,bytes,tooLarge,timedOut,timer,done=std::move(done)]() mutable{
        timer->stop();
        ApiResult result;
        result.status=reply->attribute(QNetworkRequest::HttpStatusCodeAttribute).toInt();
        if(*tooLarge||reply->bytesAvailable()>MaxResponse-bytes->size())result.errorCode="response_too_large";
        else if(*timedOut)result.errorCode="network_timeout";
        else if(result.status>=300&&result.status<400)result.errorCode="api_redirect_rejected";
        else {
            bytes->append(reply->readAll());
            QJsonParseError parse;const auto doc=QJsonDocument::fromJson(*bytes,&parse);
            if(parse.error!=QJsonParseError::NoError||!doc.isObject())
                result.errorCode=result.status?"invalid_api_response":"network_or_response_error";
            else {
                result.body=doc.object();
                if(result.status<200||result.status>=300)result.errorCode=result.body.value("detail").toObject().value("code").toString("http_error");
                else if(reply->error()!=QNetworkReply::NoError)result.errorCode="network_or_response_error";
            }
        }
        reply->deleteLater();
        done(std::move(result));
    });
    // Favorite confirmation is a bounded multi-window server workflow.
    // This only changes its response deadline; the client never retries.
    const auto action=body.value("action").toString();
    const bool favorite=method=="POST" && endpoint=="/v1/desktop-app/rooms" &&
        (action=="favorite_open" || action=="favorite_open_auto" || action=="favorite_prepare_auto" || action=="favorite_select_auto" || action=="favorite_cleanup_auto" || action=="favorite_bind_search" || action=="favorite_confirm_write" || action=="favorite_select_write" || action=="favorite_cleanup_write" || action=="favorite_open_recent" || action=="favorite_confirm" || action=="favorite_confirm_visible" || action=="favorite_confirm_existing" || action=="favorite_cancel");
    timer->start(favorite?40000:45000);
}
