#pragma once

#include <QByteArray>
#include <QJsonObject>
#include <QNetworkAccessManager>
#include <QObject>
#include <QUrl>
#include <functional>

struct ApiResult {
    int status=0;
    QJsonObject body;
    QString errorCode;
    bool ok() const {return status>=200&&status<300&&errorCode.isEmpty();}
};

class ApiClient : public QObject {
    Q_OBJECT
public:
    explicit ApiClient(QObject *parent=nullptr);
    virtual void request(const QString &method,const QString &path,const QJsonObject &body,
                         std::function<void(ApiResult)> done);
    virtual void setBaseUrl(const QUrl &url);
    virtual void setViewerToken(const QByteArray &token);
    virtual void setDeviceToken(const QByteArray &token);
    virtual bool hasViewerToken() const;
    virtual bool hasDeviceToken() const;
    virtual bool restoreDeviceToken();
    quint64 authGeneration() const{return authGeneration_;}
    virtual bool devicePersisted() const {return persisted_;}
    virtual void reset();
private:
    QString storageKey() const;
    bool storeDeviceToken();
    QUrl base_;
    QByteArray device_,viewer_;
    QNetworkAccessManager network_;
    bool persisted_=false;
    quint64 authGeneration_=0;
};
