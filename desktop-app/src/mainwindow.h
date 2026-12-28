#pragma once
#include <QMainWindow>
#include <QJsonObject>
#include <QString>
#include <functional>

class ApiClient;
struct ApiResult;
class QLineEdit;
class QLabel;
class QPushButton;
class QListWidget;
class QListWidgetItem;
class QPlainTextEdit;
class QVBoxLayout;
class QScrollArea;
class QTimer;

class MainWindow final : public QMainWindow {
    Q_OBJECT
public:
    explicit MainWindow(ApiClient *api, QWidget *parent=nullptr);
    ~MainWindow() override;
private:
    using Done = std::function<void(const ApiResult&)>;
    void request(const QString &method,const QString &path,const QJsonObject &body,Done done);
    void updateControls();
    void status(const QString &message);
    void fail(const ApiResult &result,const QString &context);
    void resetRoom();
    void enrollDevice();
    void connectServer();
    void disconnectServer();
    void refreshInstallation();
    void installOrLogin();
    void advanceLoginFlow();
    void clearLoginFlow();
    void refreshRooms();
    void chooseRoom(QListWidgetItem *item);
    void toggleFavorite();
    void rebindFavorite();
    QJsonObject rebindCandidate() const;
    void readRoom();
    void inputDraft();
    void sendDraft();
    void checkPending();
    void reconcile(const QString &state);
    void renderMessages(const QJsonObject &body);
    void clearMessages();
    bool rememberPending(const QString &id);
    QString roomPath() const;
    ApiClient *api_;
    bool connected_=false,busy_=false,clientReady_=false,loginSubmitted_=false,accountLoggedIn_=false;
    bool wineInstall_=false,kakaoInstall_=false,startAvailable_=false,staged_=false,draftUncertain_=false,dispatchKnown_=false;
    QString roomId_, roomName_, openedRowId_, pendingId_, verifiedDraft_, apiBase_;
    QString pendingAccount_, pendingPassword_;
    bool loginFlow_=false, wineRequested_=false, kakaoRequested_=false, startRequested_=false;
    QLineEdit *server_, *deviceCode_, *account_, *password_;
    QLabel *status_, *roomTitle_, *installation_, *draftStatus_, *deviceStatus_, *accountLabel_, *passwordLabel_;
    QPushButton *connect_, *disconnect_, *login_, *kakaoLogout_, *cancelLogin_, *refreshInstall_, *refreshRooms_,
                *favorite_, *rebind_, *refreshMessages_, *input_, *send_, *pending_, *resolve_, *registerDevice_, *enroll_, *forgetDevice_;
    QListWidget *recent_, *favorites_;
    QPlainTextEdit *compose_;
    QScrollArea *scroll_;
    QVBoxLayout *messages_;
    QTimer *installationTimer_, *loginDeadline_;
};
