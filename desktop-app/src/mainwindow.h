#pragma once
#include <QMainWindow>
#include <QJsonObject>
#include <QString>
#include <QDeadlineTimer>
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
class QBoxLayout;
class QGridLayout;
class QHBoxLayout;
class QProgressBar;
class QResizeEvent;
class QScrollArea;
class QTimer;

class MainWindow final : public QMainWindow {
    Q_OBJECT
public:
    explicit MainWindow(ApiClient *api, QWidget *parent=nullptr);
    ~MainWindow() override;
protected:
    void resizeEvent(QResizeEvent *event) override;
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
    void prepareKakao();
    void advancePrepareFlow();
    void clearPrepareFlow();
    void setAuthCollapsed(bool collapsed);
    void refreshRooms();
    void maybeInitialRecent(const QJsonObject &receipt,bool bootstrapRequested);
    void readRoomsForeground();
    void readInitialFavorites();
    void loadRooms(bool explicitRefresh);
    void markRoomsStale(bool retainRecent=false);
    void clearRoomLists();
    void chooseRoom(QListWidgetItem *item);
    void openFavorite(QListWidgetItem *item);
    void handleFavoriteOpen(const ApiResult &r,const QString &id,const QString &name,const QString &kind,bool selectedSplit);
    void readRoomImpl(bool cleanup,bool writeCleanup=false,const QString &boundKind={});
    void openRecentRow(const QJsonObject &row,const QJsonObject &saved={});
    QJsonObject matchingFavorite(const QJsonObject &row) const;
    bool canRevalidateRecentRow(const QJsonObject &row) const;
    void applyRooms(const QJsonObject &receipt);
    void finishFavorite(const QString &message);
    void showFavoriteChoice(const QString &message,const QString &yes,const QString &no,std::function<void(bool)> choice);
    void clearFavoriteChoice();
    void chooseFavoriteAction(bool accepted);
    bool acceptReactivated(const QJsonObject &receipt,const QString &id,const QString &name,const QString &kind,bool requireReadOnly,bool cleanup=false);
    void toggleFavorite();
    void bindFavoriteSearch();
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
    bool connected_=false,busy_=false,clientReady_=false,accountLoggedIn_=false,roomsFresh_=false,recentRevalidate_=false;
    bool wineInstall_=false,kakaoInstall_=false,startAvailable_=false,staged_=false,draftUncertain_=false,dispatchKnown_=false;
    QString roomSearchVerification_, roomId_, roomName_, openedRowId_, pendingId_, verifiedDraft_, apiBase_;
    bool initialRecentAttempted_=false,initialBootstrapAvailable_=true;
    quint64 connectionAuthGeneration_=0;
    int initialFavoritesState_=0; // 0 unknown, 1 metadata received, 2 unavailable
    bool favoriteFlow_=false,roomReadOnly_=false,roomCleanupPending_=false,roomReactivated_=false,roomReadVerified_=false;
    bool prepareFlow_=false, wineRequested_=false, kakaoRequested_=false, startRequested_=false;
    QLineEdit *server_, *deviceCode_;
    QLabel *status_, *roomTitle_, *installation_, *draftStatus_, *deviceStatus_, *loginGuidance_, *recentListStatus_;
    QPushButton *connect_, *disconnect_, *prepare_, *kakaoLogout_, *cancelPrepare_, *openLoginWeb_, *refreshInstall_, *refreshRooms_,
                *favorite_, *rebind_, *refreshMessages_, *bindSearch_, *input_, *send_, *pending_, *resolve_, *registerDevice_, *enroll_, *forgetDevice_;
    QListWidget *recent_, *favorites_;
    QPlainTextEdit *compose_;
    QScrollArea *scroll_;
    QVBoxLayout *messages_;
    QTimer *installationTimer_, *prepareDeadline_;
    QWidget *favoriteChoicePanel_=nullptr;
    QLabel *favoriteChoiceText_=nullptr;
    QPushButton *favoriteChoiceYes_=nullptr,*favoriteChoiceNo_=nullptr,*favoriteChoiceDismiss_=nullptr;
    QTimer *favoriteChoiceTimer_=nullptr;
    QDeadlineTimer favoriteChoiceDeadline_;
    quint64 favoriteAuthGeneration_=0,roomReadAuthGeneration_=0;
    std::function<void(bool)> favoriteChoice_;
    QBoxLayout *authCards_=nullptr;
    QScrollArea *authScroll_=nullptr;
    QWidget *quickBar_=nullptr;
    QGridLayout *serverButtons_=nullptr, *loginButtons_=nullptr;
    QHBoxLayout *quickButtons_=nullptr;
    QPushButton *settingsToggle_=nullptr;
    QLabel *quickStatus_=nullptr;
    bool authCollapsed_=false;
    QProgressBar *activity_=nullptr;
};
