#include "apiclient.h"
#include "mainwindow.h"
#include <QApplication>
#include <QClipboard>
#include <QLineEdit>
#include <QJsonArray>
#include <QLabel>
#include <QMessageBox>
#include <QTimer>
#include <QListWidget>
#include <QPlainTextEdit>
#include <QTextCursor>
#include <QPushButton>
#include <QSettings>
#include <QScrollBar>
#include <QTemporaryDir>
#include <QtTest/QtTest>
#include <functional>

namespace {
QString recentId(int i){return QStringLiteral("recent-row-synthetic-%1").arg(i);}
const QString SavedId=QStringLiteral("saved-favorite-synthetic-id");
const QString ConfirmationId=QStringLiteral("confirmation-synthetic-abc");
const QString FavoriteRoomId=QStringLiteral("favorite-room-synthetic-abc");
const QString WriteFinalRoomId=QStringLiteral("favorite-write-final-synthetic");
}
class FakeApi final : public ApiClient {
public:
    int calls=0, draftCalls=0, sendCalls=0, readCalls=0, openCalls=0;
    QString chosen, favorite, removed, draftText, sentText;
    bool staleFavorite=false, ambiguousFavorite=false;
    int rebindCalls=0, migratedFavoriteCount=0, recentCount=6;
    int favoriteOpenCalls=0,favoriteConfirmCalls=0,favoriteCancelCalls=0,favoriteVisibleConfirmCalls=0;
    bool favoriteVisibleOnly=false;
    int readOnlyVariant=0,cleanupVariant=0,reuseVariant=0,existingConfirmCalls=0;
    bool favoriteBlocked=false,favoritePartial=false,favoriteBadId=false,favoriteBadKind=false,favoriteBadRecent=false,favoriteBadCandidate=false;
    QString favoriteStoredKind="one_to_one";
    int explicitRefreshCalls=0,foregroundReadCalls=0,legacyRoomReadCalls=0,initialFavoritesCalls=0,initialFavoritesVariant=0,statusCalls=0;
    bool roomListFailure=false,roomListUnverified=false,statusFailure=false;
    bool deferStatus=false,deferRecent=false,serverSendActive=false,favoriteSearchActive=false;
    int bootstrapVariant=0,statusPostCalls=0,statusGetCalls=0;
    QString loginReason="uia_verified";
    std::function<void()> pendingStatusReply,pendingRecentReply;
    int installationStage=3,wineCalls=0,kakaoCalls=0,startCalls=0,loginCalls=0;
    bool loggedIn=false;
    QString processState,windowState;
    bool wrongRoom=false, sessionBodyEmpty=false;
    QJsonArray messageFixture;
    bool retainRecent=false, omitStaleOpenReceipt=false;
    int writeEvidenceVariant=0, bindRecentCalls=0;
    QString bindRecentId,bindFavoriteId,recentLabel;
    bool mixedStaleRows=false;
    int writeSearchVariant=0,writeSearchCalls=0,writeConfirmCalls=0,writeCleanupCalls=0;
    QStringList writeOrder;
    bool writeSearchBound=false;
    int splitVariant=-1, splitSelectCalls=0, splitCleanupCalls=0;
    QStringList splitOrder;
    void request(const QString &method,const QString &path,const QJsonObject &body,
                 std::function<void(ApiResult)> done) override {
        ++calls;
        ApiResult result{};
        result.status=200;
        if(path=="/v1/desktop-app/enroll") result.body={{"device_token","synthetic-device"}};
        else if(path=="/v1/desktop-app/session"){sessionBodyEmpty=body.isEmpty();result.body={{"session_token","synthetic-viewer"}};}
        else if(path=="/v1/desktop-app/session/logout"){result.body={{"state","logged_out"}};}
        else if(path=="/v1/desktop-app/favorites"&&method=="GET"){
            ++initialFavoritesCalls;
            auto saved=listing().value("favorites").toArray();
            QJsonArray metadata;
            for(const auto &value:saved){
                auto row=value.toObject();row["label"]=row.value("name");row["can_open"]=false;metadata.append(row);
            }
            if(initialFavoritesVariant==1)result.status=503;
            if(initialFavoritesVariant==2&&!metadata.isEmpty())metadata.append(metadata.at(0));
            if(initialFavoritesVariant==3&&!metadata.isEmpty()){auto row=metadata.at(0).toObject();row["can_open"]=true;metadata.replace(0,row);}
            if(initialFavoritesVariant==4&&!metadata.isEmpty()){auto row=metadata.at(0).toObject();row["label"]="synthetic preview";metadata.replace(0,row);}
            if(initialFavoritesVariant==5&&!metadata.isEmpty()){auto row=metadata.at(0).toObject();row["room_id"]=FavoriteRoomId;metadata.replace(0,row);}
            result.body={{"state","favorites"},{"favorite_scope","shared"},{"favorites",metadata}};
            if(initialFavoritesVariant==6)result.body["room_id"]=FavoriteRoomId;
        }
        else if(path=="/v1/desktop-app/status") {
            ++statusCalls;
            if(method=="POST"){++statusPostCalls;if(!body.isEmpty()){result.status=422;done(result);return;}
                if(bootstrapVariant==7){result.status=405;done(result);return;}}
            else if(method=="GET")++statusGetCalls;
            if(statusFailure){result.status=503;done(result);return;}
            result.body={{"installation",QJsonObject{
                {"client_ready",installationStage==3},{"wine_install_available",installationStage==0},
                {"kakao_install_available",installationStage==1},{"package_installed",installationStage==2},
                {"stage",installationStage==2?"installed_client_stopped":""}}},
                {"account_state",loggedIn?"logged_in":"unknown"},{"account_state_reason",loggedIn?loginReason:QString("unverified")},
                {"server_send_active",serverSendActive},{"favorite_search_active",favoriteSearchActive}};
            if(!processState.isEmpty())result.body["client_process_state"]=processState;
            if(!windowState.isEmpty())result.body["client_window_state"]=windowState;
            if(method=="POST"&&bootstrapVariant&&bootstrapVariant!=7){
                if(!loggedIn)result.body["initial_recent_state"]="pending";
                else if(bootstrapVariant==2)result.body["initial_recent_state"]="fallback";
                else if(bootstrapVariant==3)result.body["initial_recent_state"]="blocked";
                else if(bootstrapVariant==4)result.body["initial_recent_state"]="consumed";
                else {
                    auto recent=listing(true);auto rows=recent.value("rooms").toArray();auto saved=recent.value("favorites").toArray();
                    for(int i=0;i<rows.size();++i){auto row=rows.at(i).toObject();if(!row.contains("favorite"))row["favorite"]=false;rows.replace(i,row);}
                    for(int i=0;i<saved.size();++i){auto row=saved.at(i).toObject();row["label"]=row.value("name");saved.replace(i,row);}
                    if(bootstrapVariant==9&&!rows.isEmpty())rows.replace(1,rows.at(0));
                    recent["rooms"]=rows;recent["favorites"]=saved;
                    if(bootstrapVariant==5)recent["list_state"]="unverified";
                    result.body["initial_recent_state"]="ready";result.body["initial_recent"]=recent;
                }
            }
        }
        else if(path=="/v1/desktop-app/wine/install"){++wineCalls;}
        else if(path=="/v1/desktop-app/kakao/install"){++kakaoCalls;}
        else if(path=="/v1/desktop-app/lifecycle"){++startCalls;}
        else if(path=="/v1/desktop-app/kakao/login"){
            ++loginCalls;
            result.body={{"state","submitted_unconfirmed"}};
        }
        else if(path=="/v1/desktop-app/rooms" && method=="GET"){
            ++legacyRoomReadCalls;result.status=503;
        }else if((path=="/v1/desktop-app/rooms/refresh"&&method=="POST")||
                 (path=="/v1/desktop-app/rooms?foreground_only=true"&&method=="GET")){
            if(method=="POST"){++explicitRefreshCalls;if(!body.isEmpty()){result.status=422;done(result);return;}}
            else ++foregroundReadCalls;
            if(roomListFailure){result.status=503;done(result);return;}
            if(roomListUnverified){result.body={{"state","recent"},{"list_state","unverified"},{"rooms",QJsonArray{}},{"favorites",QJsonArray{}}};done(result);return;}
            result.body=listing();
        }else if(path=="/v1/desktop-app/rooms" && body.value("action")=="favorite_prepare_auto"){
            ++favoriteOpenCalls;
            if(body.value("id")!=SavedId||favorite.isEmpty()||ambiguousFavorite){result.status=409;}
            else if(splitVariant>=0){
                splitOrder.append("prepare");
                result.body={{"state","favorite_ready"},{"favorite_id",splitVariant==1?QString("wrong-favorite-id-abc"):SavedId},{"confirmation_id",ConfirmationId}};
            }
            else if(reuseVariant==1||reuseVariant==2||reuseVariant==3){
                chosen=SavedId;
                result.body={{"state","favorite_reactivated"},{"favorite_id",SavedId},{"name","Unique room"},{"room_id",FavoriteRoomId},{"room_kind",reuseVariant==3?"group":reuseVariant==2?"unknown":"one_to_one"}};
                if(reuseVariant==2)result.body["room_access"]="read_only";
                if(retainRecent)result.body["recent_revalidate"]=true;
                if(writeEvidenceVariant){
                    result.body["room_kind"]="unknown";
                    result.body["write_evidence"]=writeEvidenceVariant==3?"invalid":"exact_recent_row";
                    result.body["bound_kind"]=writeEvidenceVariant==2?"group":"one_to_one";
                    if(writeEvidenceVariant==4)result.body["room_kind"]="group";
                    if(writeEvidenceVariant==5)result.body["room_access"]="read_only";
                    if(writeEvidenceVariant==6)result.body["recent_revalidate"]="true";
                }
            }else if(reuseVariant>=4){
                result.body={{"state","favorite_existing_candidate"},{"favorite_id",SavedId},{"name","Unique room"},{"confirmation_id",ConfirmationId},{"verification","existing_window"}};
                if(reuseVariant>=7)result.body["recent_match"]=reuseVariant==8?"Unique room, changed":recentLabel;
            }else if(favoriteBlocked)result.body={{"state","favorite_blocked"},{"stage","search"},{"reason","app_favorite_rebind_unverified"},{"can_cancel",true},{"favorite_id",SavedId},{"confirmation_id",ConfirmationId}};
            else if(favoritePartial)result.body={{"state","favorite_partial"},{"stage","reactivate"},{"reason","app_favorite_room_changed"}};
            else{
                staleFavorite=true;chosen=SavedId;
                auto recent=listing(true);if(favoriteBadRecent)recent["list_state"]="unverified";
                result.body={{"state","opened"},{"favorite_id",favoriteBadId?QString("different-favorite-id-abc"):SavedId},
                    {"room_id",FavoriteRoomId},{"name",favoriteBadCandidate?"Other room":"Unique room"},{"room_kind",readOnlyVariant==1||readOnlyVariant==2?"unknown":favoriteBadKind?"group":"one_to_one"},{"verification",favoriteVisibleOnly?"visible_only":"complete"},{"recent",recent}};
                if(readOnlyVariant!=2)result.body["room_access"]=readOnlyVariant==4?"invalid":"read_only";
                if(readOnlyVariant==5)result.body["verification"]="invalid";
                if(readOnlyVariant==6)result.body={{"state","favorite_visible_candidate"},{"favorite_id",SavedId},{"name","Unique room"},{"confirmation_id",ConfirmationId},{"verification","visible_only"},{"label","Unique room, preview"}};
                if(readOnlyVariant==7)result.body.remove("room_access");
                if(readOnlyVariant==8){result.body["write_evidence"]="exact_recent_row";result.body["bound_kind"]="one_to_one";}
                if(readOnlyVariant==9){staleFavorite=false;result.body["recent"]=listing(true);}
                if(cleanupVariant){
                    result.body["state"]="favorite_opened_read_only";result.body["stage"]="clear_search";
                    result.body["reason"]=cleanupVariant==3?"app_favorite_room_changed":"app_favorite_clear_unverified";
                    result.body["room_access"]="read_only";
                    result.body["room_kind"]=cleanupVariant==2?"group":"unknown";
                    if(cleanupVariant!=4)result.body.remove("recent");
                }
            }
        }else if(path=="/v1/desktop-app/rooms" && body.value("action")=="favorite_select_auto"){
            ++splitSelectCalls;splitOrder.append("select");chosen=SavedId;
            result.body={{"state","favorite_reactivated"},{"favorite_id",SavedId},{"name","Unique room"},
                {"room_id",FavoriteRoomId},{"room_kind","unknown"},{"room_access","read_only"},{"cleanup",true}};
            if(splitVariant==2)result.body.remove("cleanup");
            if(splitVariant==3){result.body.remove("room_access");result.body["room_kind"]="one_to_one";}
            if(splitVariant==6||body.value("id")!=ConfirmationId||body.value("favorite_id")!=SavedId)result.status=504;
        }else if(path=="/v1/desktop-app/rooms" && body.value("action")=="favorite_cleanup_auto"){
            ++splitCleanupCalls;splitOrder.append("cleanup");
            result.body={{"state","favorite_cleaned"},{"favorite_id",splitVariant==7?QString("wrong-favorite-id-abc"):SavedId}};
            if(splitVariant==4||body.value("id")!=FavoriteRoomId||body.value("favorite_id")!=SavedId)result.status=504;
        }else if(path=="/v1/desktop-app/rooms" && body.value("action")=="favorite_bind_search"){
            ++writeSearchCalls;writeOrder.append("search");
            result.body={{"state","favorite_write_candidate"},{"favorite_id",SavedId},{"name","Unique room"},
                {"verification","visible_only"},{"confirmation_id",ConfirmationId},{"label","Unique room, <b>preview</b>"}};
            if(body.value("id")!=SavedId||writeSearchVariant==4)result.body["label"]="Unique room";
        }else if(path=="/v1/desktop-app/rooms" && body.value("action")=="favorite_select_write"){
            ++writeConfirmCalls;chosen=SavedId;writeOrder.append("select");
            result.body={{"state","favorite_reactivated"},{"favorite_id",SavedId},{"name","Unique room"},{"room_id",FavoriteRoomId},
                {"room_kind","one_to_one"},{"room_access","read_only"},{"cleanup_write",true},{"verification","visible_only"}};
            if(writeSearchVariant==9)result.body.remove("cleanup_write");
            if(body.value("id")!=ConfirmationId||body.value("favorite_id")!=SavedId)result.status=409;
        }else if(path=="/v1/desktop-app/rooms" && body.value("action")=="favorite_cleanup_write"){
            ++writeCleanupCalls;writeOrder.append("cleanup");chosen=SavedId;
            staleFavorite=false;writeSearchBound=true;
            result.body={{"state","favorite_reactivated"},{"favorite_id",SavedId},{"name","Unique room"},{"room_id",WriteFinalRoomId},
                {"room_kind","one_to_one"},{"bound_kind","one_to_one"},{"write_evidence","exact_search_row"},{"verification","visible_only"}};
            if(writeSearchVariant==10)result.body["verification"]="complete";
            if(writeSearchVariant==2)result.body["bound_kind"]="unknown";
            if(writeSearchVariant==3)result.body["write_evidence"]="exact_recent_row";
            if(writeSearchVariant==6)result.status=504;
            if(writeSearchVariant==7)result.body["room_id"]=FavoriteRoomId;
            if(body.value("id")!=FavoriteRoomId||body.value("favorite_id")!=SavedId)result.status=409;
        }else if(path=="/v1/desktop-app/rooms" && body.value("action")=="favorite_confirm_write"){
            ++existingConfirmCalls;chosen=SavedId;
            if(body.value("id")!=ConfirmationId||body.value("favorite_id")!=SavedId||reuseVariant<7)result.status=409;
            else result.body={{"state","favorite_reactivated"},{"favorite_id",SavedId},{"name","Unique room"},{"room_id",FavoriteRoomId},
                {"room_kind","one_to_one"},{"bound_kind","one_to_one"},{"write_evidence",reuseVariant==9?"exact_search_row":"exact_recent_row"},{"recent_revalidate",true}};
        }else if(path=="/v1/desktop-app/rooms" && body.value("action")=="favorite_confirm_existing"){
            ++existingConfirmCalls;chosen=SavedId;
            if(body.value("id")!=ConfirmationId||body.value("favorite_id")!=SavedId)result.status=409;
            else{
                result.body={{"state","favorite_reactivated"},{"favorite_id",SavedId},{"name","Unique room"},{"room_id",FavoriteRoomId},{"room_kind",reuseVariant==6?"one_to_one":"unknown"}};
                if(reuseVariant!=6)result.body["room_access"]="read_only";
            }
        }else if(path=="/v1/desktop-app/rooms" && body.value("action")=="favorite_cancel"){
            ++favoriteCancelCalls;
            if(body.value("id")!=ConfirmationId||body.value("favorite_id")!=SavedId){result.status=409;}
            else result.body={{"state","favorite_cancelled"},{"favorite_id",SavedId}};
        }else if(path=="/v1/desktop-app/rooms" && (body.value("action")=="favorite_confirm"||body.value("action")=="favorite_confirm_visible")){
            if(body.value("action")=="favorite_confirm_visible")++favoriteVisibleConfirmCalls;else ++favoriteConfirmCalls;
            result.status=409;
        }else if(path=="/v1/desktop-app/rooms" && (body.value("action")=="open"||body.value("action")=="favorite_open_recent")){
            const bool bind=body.value("action")=="favorite_open_recent";
            if(bind){++bindRecentCalls;bindRecentId=body.value("id").toString();bindFavoriteId=body.value("favorite_id").toString();}
            else ++openCalls;
            chosen=body.value("id").toString();
            result.body={{"state","opened"},{"room_id","room-"+chosen},{"name","Unique room"}};
            if(retainRecent&&!omitStaleOpenReceipt)result.body["recent_revalidate"]=true;
            if(bind||(!staleFavorite&&!favorite.isEmpty()&&favorite==chosen&&writeEvidenceVariant)){
                result.body["favorite_id"]=SavedId;result.body["room_kind"]=writeEvidenceVariant==8||writeEvidenceVariant==9?"unknown":"one_to_one";result.body["bound_kind"]=writeEvidenceVariant==9?"unknown":"one_to_one";
                result.body["write_evidence"]="exact_recent_row";
                if(bind&&writeEvidenceVariant==2)result.body["bound_kind"]="group";
                if(bind&&writeEvidenceVariant==3)result.body.remove("write_evidence");
                if(bind&&writeEvidenceVariant==4)result.body["room_access"]="read_only";
            }
        }else if(path=="/v1/desktop-app/rooms" && body.value("action")=="favorite"){
            favorite=body.value("id").toString();
            result.body={{"state","favorite"},{"favorite_id",SavedId}};
        }else if(path=="/v1/desktop-app/rooms" && body.value("action")=="rebind"){
            ++rebindCalls;
            if(body.value("favorite_id")!=SavedId||body.value("id")!=recentId(2))result.status=409;
            else{staleFavorite=false;favorite=body.value("id").toString();result.body={{"state","rebind"},{"favorite_id",SavedId}};}
        }else if(path=="/v1/desktop-app/rooms" && body.value("action")=="unfavorite"){
            removed=body.value("id").toString();
            if(removed!=SavedId)result.status=409;
            else{favorite.clear();result.body={{"state","unfavorite"}};}
        }else if(path.startsWith("/v1/desktop-app/room?")){
            ++readCalls;
            if(splitVariant>=0){splitOrder.append("read");if(splitVariant==5){result.status=504;done(result);return;}}
            if(writeConfirmCalls){
                writeOrder.append(writeSearchBound?"final-read":"interim-read");
                if(writeSearchBound&&writeSearchVariant==8){result.status=504;done(result);return;}
            }
            result.body={{"room_id",wrongRoom?"incorrect":chosen==SavedId?(writeSearchBound?WriteFinalRoomId:FavoriteRoomId):"room-"+chosen},{"name","Unique room"},
                         {"messages",QJsonArray{
                          QJsonObject{{"direction","incoming"},{"body","incoming"},{"timestamp","09:00"}},
                          QJsonObject{{"direction","outgoing"},{"body","outgoing"}}}}};
            if(!messageFixture.isEmpty())result.body["messages"]=messageFixture;
            if((chosen==SavedId&&reuseVariant==0&&!writeSearchBound)||cleanupVariant==1||reuseVariant==2||reuseVariant==4)result.body["room_access"]="read_only";
        }else if(path=="/v1/desktop-app/action" && body.value("action")=="draft"){
            ++draftCalls;draftText=body.value("text").toString();result.body={{"state","draft_verified"}};
        }else if(path=="/v1/desktop-app/action" && body.value("action")=="send"){
            ++sendCalls;sentText=body.value("text").toString();result.body={{"state","dispatched_unconfirmed"}};
        }else result.status=503;
        if(deferStatus&&path=="/v1/desktop-app/status"){
            pendingStatusReply=[done=std::move(done),result]{done(result);};return;
        }
        if(deferRecent&&path=="/v1/desktop-app/rooms/refresh"){
            pendingRecentReply=[done=std::move(done),result]{done(result);};return;
        }
        done(result);
    }
    QJsonObject listing(bool bounded=false)const {
            QJsonArray rows;
            for(int i=0;i<(bounded?qMin(5,recentCount):recentCount);i++){
                bool unique=i==2&&!ambiguousFavorite;
                auto row=QJsonObject{{"id",recentId(i)},{"name",i==2||(ambiguousFavorite&&i==3)?"Unique room":"Duplicate room"},
                                     {"label",i==2&&!recentLabel.isEmpty()?recentLabel:QString("Same display")},{"can_open",unique}};
                if(mixedStaleRows){
                    const QStringList names{"Bare room","Count room","Unique room","Duplicate room","Duplicate room"};
                    const QStringList labels{"Bare room",QStringLiteral("Count room, 2명"),"Unique room, verified preview","Duplicate room, preview one","Duplicate room, preview two"};
                    if(i<names.size()){row["name"]=names.at(i);row["label"]=labels.at(i);row["can_open"]=true;}
                }
                if(!staleFavorite&&!favorite.isEmpty()&&recentId(i)==favorite){
                    row["favorite"]=true;row["favorite_id"]=SavedId;
                }
                rows.append(row);
            }
            QJsonArray favorites;
            if(!favorite.isEmpty()) favorites.append(QJsonObject{{"id",SavedId},{"favorite_id",SavedId},
                           {"name","Unique room"},{"label","Unique room, synthetic hidden preview"},{"can_open",!staleFavorite},{"favorite",true},{"kind",favoriteStoredKind}});
            for(int i=0;i<migratedFavoriteCount;++i)
                favorites.append(QJsonObject{{"id",QString("legacy-favorite-%1-synthetic").arg(i)},{"favorite_id",QString("legacy-favorite-%1-synthetic").arg(i)},{"kind","unknown"},{"name",QString("Saved %1").arg(i)},
                    {"label",QString("Saved %1").arg(i)},{"can_open",false},{"favorite",true}});
            return {{"state","recent"},{"list_state","read"},{"rooms",rows},{"favorites",favorites},{"favorite_scope","shared"}};
    }

};

class DesktopTest final : public QObject {
    Q_OBJECT
private slots:
    void initTestCase(){
        QVERIFY(settings_.isValid());
        QCoreApplication::setOrganizationName("KakaoDesktopSyntheticTest");
        QCoreApplication::setApplicationName("KakaoDesktopSyntheticTest");
        QSettings::setDefaultFormat(QSettings::IniFormat);
        QSettings::setPath(QSettings::IniFormat,QSettings::UserScope,settings_.path());
    }
    void initialStateBlocksSending(){
        FakeApi api;
        MainWindow window(&api);
        window.show();
        auto *compose=window.findChild<QPlainTextEdit*>("composeMessage");
        auto *send=window.findChild<QPushButton*>("sendMessage");
        auto *input=window.findChild<QPushButton*>("inputDraft");
        QVERIFY(compose && send && input);
        QVERIFY(!compose->isEnabled());
        QVERIFY(!input->isEnabled());
        QVERIFY(!send->isEnabled());
        compose->setPlainText(QStringLiteral("테스트 초안"));
        QVERIFY(!input->isEnabled());
        QVERIFY(!send->isEnabled());
        send->click();
        input->click();
        QCOMPARE(api.calls,0);
        auto *recent=window.findChild<QListWidget*>("recentRooms");
        auto *favorites=window.findChild<QListWidget*>("favoriteRooms");
        QVERIFY(recent && favorites);
        QCOMPARE(recent->count(),0);
        QCOMPARE(favorites->count(),0);
    }
    void deviceCodeMaskedAndAccountCredentialsNotCollected(){
        FakeApi api;
        MainWindow window(&api);
        auto *code=window.findChild<QLineEdit*>("deviceCode");
        QVERIFY(code);
        QCOMPARE(code->echoMode(),QLineEdit::Password);
        QVERIFY(code->text().isEmpty());
        QVERIFY(!window.findChild<QLineEdit*>("viewerPassword"));
        QVERIFY(!window.findChild<QLineEdit*>("kakaoAccount"));
        QVERIFY(!window.findChild<QLineEdit*>("kakaoPassword"));
        QVERIFY(!window.findChild<QPushButton*>("kakaoLogin"));
    }
    void invalidServerUrlDoesNotCallApi(){
        FakeApi api;
        MainWindow window(&api);
        auto *url=window.findChild<QLineEdit*>("serverUrl");
        auto *code=window.findChild<QLineEdit*>("deviceCode");
        auto *button=window.findChild<QPushButton*>("enrollDevice");
        QVERIFY(url && code && button);
        QVERIFY(button->isEnabled());
        url->setText(QStringLiteral("http://localhost"));
        code->setText(QStringLiteral("synthetic-code"));
        button->click();
        QCOMPARE(api.calls,0);
        url->setText(QStringLiteral("https://user:pass@example.invalid"));
        button->click();
        QCOMPARE(api.calls,0);
    }
    void networkAdmissionAndDeviceStorage(){
        ApiClient api;
        ApiResult result;
        bool called=false;
        auto callback=[&](ApiResult r){result=r;called=true;};
        api.setBaseUrl(QUrl("http://synthetic.invalid"));
        api.request("POST","/v1/desktop-app/enroll",{},callback);
        QVERIFY(called);QCOMPARE(result.errorCode,QString("invalid_api_url"));
        api.setBaseUrl(QUrl("https://synthetic.invalid/admission"));
        called=false;
        api.request("GET","/v1/desktop-app/status",{},callback);
        QVERIFY(called);QCOMPARE(result.errorCode,QString("app_device_grant_required"));
        called=false;
        api.request("POST","/v1/desktop/session",{},callback);
        QVERIFY(called);QCOMPARE(result.errorCode,QString("invalid_api_url"));
        called=false;
        api.request("POST","/v1/desktop-app/kakao/login",{},callback);
        QVERIFY(called);QCOMPARE(result.errorCode,QString("invalid_api_url"));
        called=false;
        api.request("GET","/v1/desktop-app/rooms",{},callback);
        QVERIFY(called);QCOMPARE(result.errorCode,QString("invalid_api_url"));
        called=false;
        api.request("GET","/v1/desktop-app/rooms?foreground_only=false",{},callback);
        QVERIFY(called);QCOMPARE(result.errorCode,QString("invalid_api_url"));
        called=false;
        api.request("GET","/v1/desktop-app/rooms?foreground_only=true",{},callback);
        QVERIFY(called);QCOMPARE(result.errorCode,QString("app_device_grant_required"));
        called=false;
        api.request("POST","/v1/desktop-app/rooms/refresh",{},callback);
        QVERIFY(called);QCOMPARE(result.errorCode,QString("app_device_grant_required"));
        const QByteArray token(43,'x');
        api.setDeviceToken(token);
        QVERIFY(api.hasDeviceToken());QVERIFY(!api.hasViewerToken());
        called=false;
        api.request("GET","/v1/desktop-app/status",{},callback);
        QVERIFY(called);QCOMPARE(result.errorCode,QString("app_viewer_session_expired"));
        ApiClient another;
        another.setBaseUrl(QUrl("https://synthetic.invalid/admission"));
#ifdef Q_OS_WIN
        QVERIFY(api.devicePersisted());
        QVERIFY(another.restoreDeviceToken());
        QVERIFY(another.hasDeviceToken());
        const QSettings settings;
        for(const auto &key:settings.allKeys())
            QVERIFY(!settings.value(key).toByteArray().contains(token));
#else
        QVERIFY(!api.devicePersisted());
        QVERIFY(!another.restoreDeviceToken());
        QVERIFY(!another.hasDeviceToken());
#endif
        another.setBaseUrl(QUrl("https://synthetic.invalid/other-server"));
        QVERIFY(!another.restoreDeviceToken());
        QVERIFY(!another.hasDeviceToken());
        api.reset();
        another.setBaseUrl(QUrl("https://synthetic.invalid/admission"));
        QVERIFY(!another.restoreDeviceToken());
    }
    void prepareInstallationAndManualLoginOnly(){
        FakeApi api;
        api.installationStage=0;
        MainWindow window(&api);
        window.show();
        auto btn=[&](const char *name){return window.findChild<QPushButton*>(name);};
        auto field=[&](const char *name){return window.findChild<QLineEdit*>(name);};
        field("serverUrl")->setText("https://synthetic.invalid/install");
        field("deviceCode")->setText("synthetic-code");
        btn("enrollDevice")->click();
        btn("connectServer")->click();
        QVERIFY(btn("prepareKakao")->isEnabled());
        QVERIFY(!field("kakaoAccount"));QVERIFY(!field("kakaoPassword"));
        QTimer::singleShot(0,&window,[]{
            auto *dialog=qobject_cast<QMessageBox*>(QApplication::activeModalWidget());
            if(dialog)dialog->button(QMessageBox::Yes)->click();
        });
        btn("prepareKakao")->click();
        QCOMPARE(api.wineCalls,1);QCOMPARE(api.loginCalls,0);
        QVERIFY(!btn("prepareKakao")->isEnabled());
        QVERIFY(btn("cancelPrepare")->isVisible());
        btn("refreshInstallation")->click();QCOMPARE(api.wineCalls,1);
        api.installationStage=1;
        btn("refreshInstallation")->click();QCOMPARE(api.kakaoCalls,1);
        btn("refreshInstallation")->click();QCOMPARE(api.kakaoCalls,1);
        api.installationStage=2;
        btn("refreshInstallation")->click();QCOMPARE(api.startCalls,1);
        btn("refreshInstallation")->click();QCOMPARE(api.startCalls,1);
        api.installationStage=3;
        btn("refreshInstallation")->click();QCOMPARE(api.loginCalls,0);
        QVERIFY(!btn("cancelPrepare")->isVisible());
        QVERIFY(btn("openLoginWeb")->isVisible());
        // Never open the real web login page from automated tests.
        btn("refreshInstallation")->click();QCOMPARE(api.loginCalls,0);
        api.loggedIn=true;
        btn("refreshInstallation")->click();
        QVERIFY(!btn("openLoginWeb")->isVisible());
        QVERIFY(!field("kakaoAccount"));QVERIFY(!field("kakaoPassword"));
        QCOMPARE(api.loginCalls,0);
    }
    void staleStoppedStageCannotStartRunningOrUnverifiedProcess(){
        FakeApi api;
        api.installationStage=2;api.processState="running";
        MainWindow window(&api);window.show();
        auto btn=[&](const char *name){return window.findChild<QPushButton*>(name);};
        window.findChild<QLineEdit*>("serverUrl")->setText("https://synthetic.invalid/process-status");
        window.findChild<QLineEdit*>("deviceCode")->setText("synthetic-code");
        btn("enrollDevice")->click();btn("connectServer")->click();
        auto *status=window.findChild<QLabel*>("connectionStatus");
        QVERIFY(status->text().contains(QStringLiteral("실행 중")));
        QVERIFY(!btn("prepareKakao")->isEnabled());
        api.processState="unknown";btn("refreshInstallation")->click();
        QVERIFY(status->text().contains(QStringLiteral("확인하지 못했습니다")));
        QVERIFY(!btn("prepareKakao")->isEnabled());
        api.processState="stopped";btn("refreshInstallation")->click();
        QVERIFY(status->text().contains(QStringLiteral("중지되어 있습니다")));
        QVERIFY(btn("prepareKakao")->isEnabled());
        QCOMPARE(api.startCalls,0);
    }
    void staleFavoriteSearchAutoOpens(){
        FakeApi api;
        api.loggedIn=true;api.favorite=recentId(2);api.staleFavorite=true;api.ambiguousFavorite=true;
        MainWindow window(&api);window.show();
        auto btn=[&](const char *name){return window.findChild<QPushButton*>(name);};
        auto field=[&](const char *name){return window.findChild<QLineEdit*>(name);};
        field("serverUrl")->setText("https://synthetic.invalid/favorites-search");
        field("deviceCode")->setText("synthetic-code");
        btn("enrollDevice")->click();btn("connectServer")->click();
        auto *favorites=window.findChild<QListWidget*>("favoriteRooms");
        auto *recent=window.findChild<QListWidget*>("recentRooms");
        QCOMPARE(favorites->item(0)->text(),QStringLiteral("★ Unique room"));
        const auto clickFavorite=[&]{QTest::mouseClick(favorites->viewport(),Qt::LeftButton,Qt::NoModifier,favorites->visualItemRect(favorites->item(0)).center());};
        clickFavorite();QCOMPARE(api.favoriteOpenCalls,1);QCOMPARE(api.favoriteConfirmCalls,0);
        QVERIFY(!recent->isEnabled());QVERIFY(favorites->isEnabled());
        api.ambiguousFavorite=false;
        clickFavorite();
        QVERIFY(!window.findChild<QWidget*>("favoriteChoicePanel")->isVisible());
        QVERIFY(!QApplication::activeModalWidget());QCOMPARE(api.favoriteConfirmCalls,0);QCOMPARE(api.favoriteOpenCalls,2);
        QCOMPARE(api.openCalls,0);QCOMPARE(api.readCalls,1);QVERIFY(recent->isEnabled());
        QCOMPARE(api.chosen,SavedId);
        QCOMPARE(window.findChild<QLabel*>("roomTitle")->text(),QString("Unique room"));
        // No implicit list GET or repeated native search after the final receipt.
        QCOMPARE(api.explicitRefreshCalls,1);QCOMPARE(api.foregroundReadCalls,0);
        // A deliberate re-click must reactivate a possibly background
        // exact native window, even when the same room is displayed.
        api.reuseVariant=1;
        clickFavorite();QCOMPARE(api.favoriteOpenCalls,3);QCOMPARE(api.favoriteConfirmCalls,0);
        QCOMPARE(api.readCalls,2);QVERIFY(!recent->isEnabled());QVERIFY(favorites->isEnabled());
        api.staleFavorite=false;btn("refreshRooms")->click();QVERIFY(recent->isEnabled());
        // Removing via a recent row uses the persistent favorite ID.
        QTest::mouseClick(recent->viewport(),Qt::LeftButton,Qt::NoModifier,recent->visualItemRect(recent->item(2)).center());
        QVERIFY(btn("toggleFavorite")->isEnabled());
        btn("toggleFavorite")->click();QCOMPARE(api.removed,SavedId);QCOMPARE(favorites->count(),0);
    }
    void visibleFavoriteAutoOpensReadOnly_data(){
        QTest::addColumn<bool>("readOnly");
        QTest::newRow("known-kind")<<false;
        QTest::newRow("unknown-kind-readonly")<<true;
    }
    void visibleFavoriteAutoOpensReadOnly(){
        QFETCH(bool,readOnly);
        FakeApi api;api.loggedIn=true;api.favorite=recentId(2);api.staleFavorite=true;api.favoriteVisibleOnly=true;
        api.readOnlyVariant=readOnly?1:0;
        api.loggedIn=true;api.windowState="main";
        MainWindow window(&api);window.show();
        auto btn=[&](const char *name){return window.findChild<QPushButton*>(name);};
        window.findChild<QLineEdit*>("serverUrl")->setText("https://synthetic.invalid/visible-favorite");
        window.findChild<QLineEdit*>("deviceCode")->setText("synthetic-code");
        btn("enrollDevice")->click();btn("connectServer")->click();
        auto *favorites=window.findChild<QListWidget*>("favoriteRooms");
        QTest::mouseClick(favorites->viewport(),Qt::LeftButton,Qt::NoModifier,favorites->visualItemRect(favorites->item(0)).center());
        QVERIFY(!window.findChild<QWidget*>("favoriteChoicePanel")->isVisible());QVERIFY(!QApplication::activeModalWidget());
        QCOMPARE(api.favoriteOpenCalls,1);QCOMPARE(api.favoriteVisibleConfirmCalls,0);QCOMPARE(api.favoriteConfirmCalls,0);QCOMPARE(api.readCalls,1);
        QVERIFY(!window.findChild<QPlainTextEdit*>("composeMessage")->isEnabled());
        QVERIFY(!btn("inputDraft")->isEnabled());QVERIFY(!btn("sendMessage")->isEnabled());
        QVERIFY(window.findChild<QLabel*>("draftStatus")->text().contains(QStringLiteral("전체 유일성 미확인")));
        QCOMPARE(api.draftCalls,0);QCOMPARE(api.sendCalls,0);
    }
    void blockedFavoriteSearchCleanupOnlyOnExplicitApproval(){
        FakeApi api;api.loggedIn=true;api.favorite=recentId(2);api.staleFavorite=true;api.favoriteBlocked=true;
        MainWindow window(&api);window.show();
        auto btn=[&](const char *name){return window.findChild<QPushButton*>(name);};
        window.findChild<QLineEdit*>("serverUrl")->setText("https://synthetic.invalid/blocked-favorite-cleanup");
        window.findChild<QLineEdit*>("deviceCode")->setText("synthetic-code");
        btn("enrollDevice")->click();btn("connectServer")->click();
        auto *favorites=window.findChild<QListWidget*>("favoriteRooms");
        QTest::mouseClick(favorites->viewport(),Qt::LeftButton,Qt::NoModifier,favorites->visualItemRect(favorites->item(0)).center());
        QVERIFY(window.findChild<QWidget*>("favoriteChoicePanel")->isVisible());
        QVERIFY(!QApplication::activeModalWidget());btn("favoriteChoiceCancel")->click();
        QCOMPARE(api.favoriteOpenCalls,1);QCOMPARE(api.favoriteCancelCalls,0);QCOMPARE(api.favoriteConfirmCalls,0);
        QTest::mouseClick(favorites->viewport(),Qt::LeftButton,Qt::NoModifier,favorites->visualItemRect(favorites->item(0)).center());
        QVERIFY(window.findChild<QWidget*>("favoriteChoicePanel")->isVisible());
        QVERIFY(!QApplication::activeModalWidget());btn("favoriteChoiceConfirm")->click();
        QCOMPARE(api.favoriteOpenCalls,2);QCOMPARE(api.favoriteCancelCalls,1);QCOMPARE(api.favoriteConfirmCalls,0);
        QCOMPARE(api.readCalls,0);QVERIFY(!btn("sendMessage")->isEnabled());
    }
    void favoriteSearchInvalidAndPartialReceipts_data(){
        QTest::addColumn<int>("failure");
        QTest::newRow("candidate-wrong-name")<<0;
        QTest::newRow("partial-reactivate")<<1;
        QTest::newRow("final-wrong-favorite")<<2;
        QTest::newRow("final-wrong-kind")<<3;
        QTest::newRow("final-stale-list")<<4;
    }
    void favoriteSearchInvalidAndPartialReceipts(){
        QFETCH(int,failure);FakeApi api;
        api.loggedIn=true;api.favorite=recentId(2);api.staleFavorite=true;
        api.favoriteBadCandidate=failure==0;api.favoritePartial=failure==1;api.favoriteBadId=failure==2;
        api.favoriteBadKind=failure==3;api.favoriteBadRecent=failure==4;
        MainWindow window(&api);window.show();
        auto btn=[&](const char *name){return window.findChild<QPushButton*>(name);};
        window.findChild<QLineEdit*>("serverUrl")->setText(QString("https://synthetic.invalid/favorite-fail-%1").arg(failure));
        window.findChild<QLineEdit*>("deviceCode")->setText("synthetic-code");
        btn("enrollDevice")->click();btn("connectServer")->click();
        auto *favorites=window.findChild<QListWidget*>("favoriteRooms");
        auto *recent=window.findChild<QListWidget*>("recentRooms");
        const auto previous=recent->item(0)->text();
        QTest::mouseClick(favorites->viewport(),Qt::LeftButton,Qt::NoModifier,favorites->visualItemRect(favorites->item(0)).center());
        QVERIFY(!window.findChild<QWidget*>("favoriteChoicePanel")->isVisible());
        QCOMPARE(api.favoriteOpenCalls,1);QCOMPARE(api.favoriteConfirmCalls,0);
        QCOMPARE(api.readCalls,0);QCOMPARE(api.openCalls,0);QCOMPARE(api.foregroundReadCalls,0);
        QCOMPARE(recent->count(),5);QCOMPARE(recent->item(0)->text(),previous);QVERIFY(!recent->isEnabled());
        QVERIFY(favorites->isEnabled());QVERIFY(!btn("inputDraft")->isEnabled());QVERIFY(!btn("sendMessage")->isEnabled());
    }
    void readOnlyFavorite_data(){
        QTest::addColumn<int>("variant");
        QTest::newRow("valid")<<1;
        QTest::newRow("unknown-without-marker")<<2;
        QTest::newRow("known-type-read-only")<<3;
        QTest::newRow("unexpected-marker")<<4;QTest::newRow("invalid-verification")<<5;
        QTest::newRow("legacy-visible-candidate")<<6;QTest::newRow("known-writable")<<7;
        QTest::newRow("strong-marker-forbidden")<<8;QTest::newRow("unverified-binding-forbidden")<<9;
    }
    void readOnlyFavorite(){
        QFETCH(int,variant);FakeApi api;api.loggedIn=true;api.favorite=recentId(2);api.staleFavorite=true;api.readOnlyVariant=variant;
        MainWindow window(&api);window.show();
        auto btn=[&](const char *name){return window.findChild<QPushButton*>(name);};
        window.findChild<QLineEdit*>("serverUrl")->setText(QString("https://synthetic.invalid/readonly-%1").arg(variant));
        window.findChild<QLineEdit*>("deviceCode")->setText("synthetic-code");
        btn("enrollDevice")->click();btn("connectServer")->click();
        auto *favorites=window.findChild<QListWidget*>("favoriteRooms");
        QTest::mouseClick(favorites->viewport(),Qt::LeftButton,Qt::NoModifier,favorites->visualItemRect(favorites->item(0)).center());
        QVERIFY(!window.findChild<QWidget*>("favoriteChoicePanel")->isVisible());
        QVERIFY(!QApplication::activeModalWidget());
        QCOMPARE(api.readCalls,variant==1||variant==3?1:0);
        QCOMPARE(api.favoriteOpenCalls,1);QCOMPARE(api.favoriteConfirmCalls,0);QCOMPARE(api.favoriteVisibleConfirmCalls,0);
        auto *compose=window.findChild<QPlainTextEdit*>("composeMessage");
        QVERIFY(!compose->isEnabled());
        compose->setPlainText("synthetic");
        QVERIFY(!btn("inputDraft")->isEnabled());QVERIFY(!btn("sendMessage")->isEnabled());
        btn("inputDraft")->click();btn("sendMessage")->click();
        QCOMPARE(api.draftCalls,0);QCOMPARE(api.sendCalls,0);
        if(variant==1||variant==3)QVERIFY(window.findChild<QLabel*>("draftStatus")->text().contains(QStringLiteral("읽기 전용")));
    }
    void splitFavoriteProtocol_data(){
        QTest::addColumn<int>("variant");
        QTest::newRow("prepare-select-read-cleanup")<<0;QTest::newRow("wrong-ready-id")<<1;QTest::newRow("missing-cleanup")<<2;
        QTest::newRow("unexpected-write")<<3;QTest::newRow("cleanup-timeout")<<4;QTest::newRow("read-timeout")<<5;
        QTest::newRow("select-timeout")<<6;QTest::newRow("cleanup-wrong-id")<<7;
    }
    void splitFavoriteProtocol(){
        QFETCH(int,variant);FakeApi api;api.loggedIn=true;api.favorite=recentId(2);api.staleFavorite=true;api.splitVariant=variant;
        MainWindow window(&api);window.show();auto btn=[&](const char *name){return window.findChild<QPushButton*>(name);};
        window.findChild<QLineEdit*>("serverUrl")->setText(QString("https://synthetic.invalid/split-%1").arg(variant));
        window.findChild<QLineEdit*>("deviceCode")->setText("synthetic-code");
        btn("enrollDevice")->click();btn("connectServer")->click();
        auto *favorites=window.findChild<QListWidget*>("favoriteRooms");auto *recent=window.findChild<QListWidget*>("recentRooms");
        QTest::mouseClick(favorites->viewport(),Qt::LeftButton,Qt::NoModifier,favorites->visualItemRect(favorites->item(0)).center());
        const bool read=variant==0||variant==4||variant==5||variant==7;
        const bool cleanup=variant==0||variant==4||variant==7;
        QCOMPARE(api.favoriteOpenCalls,1);QCOMPARE(api.splitSelectCalls,variant==1?0:1);QCOMPARE(api.readCalls,read?1:0);
        QCOMPARE(api.splitCleanupCalls,cleanup?1:0);QCOMPARE(api.favoriteConfirmCalls,0);
        QStringList expected{"prepare"};if(variant!=1)expected.append("select");if(read)expected.append("read");if(cleanup)expected.append("cleanup");
        QCOMPARE(api.splitOrder,expected);
        QVERIFY(!window.findChild<QWidget*>("favoriteChoicePanel")->isVisible());QVERIFY(!recent->isEnabled());
        QVERIFY(!window.findChild<QPlainTextEdit*>("composeMessage")->isEnabled());
        QCOMPARE(btn("bindFavoriteSearch")->isVisible(),variant==0);
        if(variant==4||variant==7){
            QVERIFY(!favorites->isEnabled());
            QCOMPARE(window.findChild<QLabel*>("roomTitle")->text(),QString("Unique room"));
            QCOMPARE(window.findChildren<QLabel*>("bubbleBody").size(),2);
            btn("refreshMessages")->click();QCOMPARE(api.splitCleanupCalls,1); // never retry uncertain cleanup
        }
        QCOMPARE(api.draftCalls,0);QCOMPARE(api.sendCalls,0);
    }
    void optionalWriteSearch_data(){
        QTest::addColumn<int>("variant");
        QTest::newRow("confirm")<<0;QTest::newRow("cancel")<<1;QTest::newRow("bad-bound-kind")<<2;
        QTest::newRow("bad-evidence")<<3;QTest::newRow("bare-label-blocked")<<4;QTest::newRow("auth-change")<<5;
        QTest::newRow("cleanup-timeout")<<6;QTest::newRow("same-token")<<7;QTest::newRow("final-read-timeout")<<8;QTest::newRow("interim-missing-cleanup")<<9;QTest::newRow("verification-mismatch")<<10;
    }
    void optionalWriteSearch(){
        QFETCH(int,variant);FakeApi api;api.loggedIn=true;api.favorite=recentId(2);api.staleFavorite=true;api.writeSearchVariant=variant;
        MainWindow window(&api);window.show();auto btn=[&](const char *name){return window.findChild<QPushButton*>(name);};
        window.findChild<QLineEdit*>("serverUrl")->setText(QString("https://synthetic.invalid/write-search-%1").arg(variant));
        window.findChild<QLineEdit*>("deviceCode")->setText("synthetic-code");
        btn("enrollDevice")->click();btn("connectServer")->click();
        auto *favorites=window.findChild<QListWidget*>("favoriteRooms");
        QTest::mouseClick(favorites->viewport(),Qt::LeftButton,Qt::NoModifier,favorites->visualItemRect(favorites->item(0)).center());
        QCOMPARE(api.readCalls,1);QCOMPARE(api.writeSearchCalls,0);QVERIFY(!window.findChild<QWidget*>("favoriteChoicePanel")->isVisible());
        QVERIFY(btn("bindFavoriteSearch")->isEnabled());QVERIFY(!window.findChild<QPlainTextEdit*>("composeMessage")->isEnabled());
        btn("bindFavoriteSearch")->click();QCOMPARE(api.writeSearchCalls,1);QCOMPARE(api.writeConfirmCalls,0);
        QCOMPARE(window.findChild<QWidget*>("favoriteChoicePanel")->isVisible(),variant!=4);
        if(variant!=4){
            const auto label=window.findChild<QLabel*>("favoriteChoiceText");QVERIFY(label->text().contains("<b>preview</b>"));QCOMPARE(label->textFormat(),Qt::PlainText);
            if(variant==5)api.setViewerToken("changed");
            btn(variant==1?"favoriteChoiceCancel":"favoriteChoiceConfirm")->click();
        }
        const bool selected=variant==0||variant==2||variant==3||variant>=6;
        const bool cleaned=selected&&variant!=9;
        QCOMPARE(api.writeConfirmCalls,selected?1:0);QCOMPARE(api.writeCleanupCalls,cleaned?1:0);
        QCOMPARE(api.favoriteCancelCalls,variant==1?1:0);QCOMPARE(api.readCalls,variant==0||variant==8?3:cleaned?2:1);
        QStringList order{"search"};if(selected)order.append("select");if(cleaned){order.append("interim-read");order.append("cleanup");}
        if(variant==0||variant==8)order.append("final-read");QCOMPARE(api.writeOrder,order);
        QCOMPARE(window.findChild<QPlainTextEdit*>("composeMessage")->isEnabled(),variant==0);
        QVERIFY(!btn("bindFavoriteSearch")->isVisible());QCOMPARE(api.draftCalls,0);QCOMPARE(api.sendCalls,0);
    }
    void readonlyMediaAndUnresolvedParent(){
        FakeApi api;api.loggedIn=true;api.favorite=recentId(2);api.staleFavorite=true;api.reuseVariant=2;
        const QString literal=QStringLiteral("<b>원문</b>\n오전 09:00");
        auto conflict=[&](const QJsonValue &raw){return QJsonObject{
            {"status","provider_conflict"},{"direction","outgoing"},{"raw_parent_name",raw},
            {"body","unverified body"},{"text","unverified text"},{"date","unverified date"},{"timestamp","unverified time"}};};
        api.messageFixture={
            conflict(literal),conflict(QString(2049,'x')),conflict(QStringLiteral(" \t\n")),
            conflict(QString("x")+QChar(0x7f)),conflict(123),
            QJsonObject{{"status","photo"},{"body","not photo content"},{"preview_id","synthetic-preview"}},
            QJsonObject{{"status","video"},{"text","not video content"}},
            QJsonObject{{"status","file"},{"text","not file content"}},
            QJsonObject{{"status","provider_unavailable"},{"raw_parent_name","unverified literal"},{"text","invalid"}},
            QJsonObject{{"status","read"},{"direction","incoming"},{"text","verified body"},{"timestamp","09:01"}}
        };
        MainWindow window(&api);window.show();
        auto btn=[&](const char *name){return window.findChild<QPushButton*>(name);};
        window.findChild<QLineEdit*>("serverUrl")->setText("https://synthetic.invalid/readonly-media");
        window.findChild<QLineEdit*>("deviceCode")->setText("synthetic-code");
        btn("enrollDevice")->click();btn("connectServer")->click();
        auto *favorites=window.findChild<QListWidget*>("favoriteRooms");
        QTest::mouseClick(favorites->viewport(),Qt::LeftButton,Qt::NoModifier,favorites->visualItemRect(favorites->item(0)).center());
        QCOMPARE(api.readCalls,1);
        QVERIFY(!window.findChild<QWidget*>("favoriteChoicePanel")->isVisible());
        const auto bodies=window.findChildren<QLabel*>("bubbleBody");
        QCOMPARE(bodies.size(),10);
        QCOMPARE(bodies.at(0)->text(),literal);
        QCOMPARE(bodies.at(0)->textFormat(),Qt::PlainText);
        QCOMPARE(bodies.at(0)->parentWidget()->objectName(),QString("unknownBubble"));
        const auto notices=window.findChildren<QLabel*>("bubbleRawParentNotice");
        QCOMPARE(notices.size(),1);
        QCOMPARE(notices.first()->text(),QStringLiteral("접근성 원문(본문 분리 미확인)"));
        QCOMPARE(notices.first()->textFormat(),Qt::PlainText);
        for(int i=1;i<=4;++i)QCOMPARE(bodies.at(i)->text(),QStringLiteral("본문을 확인하지 못했어요."));
        QCOMPARE(bodies.at(5)->text(),QStringLiteral("사진 · 미리보기 미지원"));
        QCOMPARE(bodies.at(6)->text(),QStringLiteral("동영상 · 미리보기 미지원"));
        QCOMPARE(bodies.at(7)->text(),QStringLiteral("파일 · 미리보기 미지원"));
        QCOMPARE(bodies.at(8)->text(),QStringLiteral("본문을 확인하지 못했어요."));
        QCOMPARE(bodies.at(9)->text(),QStringLiteral("verified body"));
        const auto stamps=window.findChildren<QLabel*>("bubbleTimestamp");
        QCOMPARE(stamps.size(),1);QCOMPARE(stamps.first()->text(),QString("09:01"));
        QVERIFY(!window.findChild<QPlainTextEdit*>("composeMessage")->isEnabled());
        QVERIFY(!btn("inputDraft")->isEnabled());QVERIFY(!btn("sendMessage")->isEnabled());
        btn("inputDraft")->click();btn("sendMessage")->click();
        QCOMPARE(api.draftCalls,0);QCOMPARE(api.sendCalls,0);
    }
    void incompleteCleanupReadOnly_data(){
        QTest::addColumn<int>("variant");
        QTest::newRow("valid")<<1;QTest::newRow("kind-mismatch")<<2;
        QTest::newRow("reason-mismatch")<<3;QTest::newRow("unexpected-recent")<<4;
    }
    void incompleteCleanupReadOnly(){
        QFETCH(int,variant);FakeApi api;api.loggedIn=true;api.favorite=recentId(2);api.staleFavorite=true;api.cleanupVariant=variant;
        MainWindow window(&api);window.show();
        auto btn=[&](const char *name){return window.findChild<QPushButton*>(name);};
        window.findChild<QLineEdit*>("serverUrl")->setText(QString("https://synthetic.invalid/partial-%1").arg(variant));
        window.findChild<QLineEdit*>("deviceCode")->setText("synthetic-code");
        btn("enrollDevice")->click();btn("connectServer")->click();
        auto *favorites=window.findChild<QListWidget*>("favoriteRooms");
        QTest::mouseClick(favorites->viewport(),Qt::LeftButton,Qt::NoModifier,favorites->visualItemRect(favorites->item(0)).center());
        QVERIFY(!window.findChild<QWidget*>("favoriteChoicePanel")->isVisible());
        QVERIFY(!QApplication::activeModalWidget());
        QCOMPARE(api.readCalls,variant==1?1:0);
        QVERIFY(!window.findChild<QPlainTextEdit*>("composeMessage")->isEnabled());
        QVERIFY(!btn("sendMessage")->isEnabled());QVERIFY(!btn("inputDraft")->isEnabled());
        if(variant==1){
            QVERIFY(!favorites->isEnabled());QVERIFY(window.findChild<QLabel*>("draftStatus")->text().contains(QStringLiteral("정리 미완료")));
            auto *refresh=btn("refreshMessages");QVERIFY(refresh);QVERIFY(refresh->isEnabled());refresh->click();QCOMPARE(api.readCalls,2);
        }
        QCOMPARE(api.draftCalls,0);QCOMPARE(api.sendCalls,0);
    }
    void reopenedFavorite_data(){
        QTest::addColumn<int>("variant");
        QTest::newRow("pinned-writable")<<1;
        QTest::newRow("pinned-readonly")<<2;
        QTest::newRow("pinned-kind-mismatch")<<3;
        QTest::newRow("existing-confirm-readonly")<<4;
        QTest::newRow("existing-cancel")<<5;
        QTest::newRow("existing-writable-rejected")<<6;
        QTest::newRow("existing-exact-recent-selected")<<7;
        QTest::newRow("existing-stale-preview")<<8;
        QTest::newRow("existing-wrong-proof")<<9;
    }
    void reopenedFavorite(){
        QFETCH(int,variant);FakeApi api;api.loggedIn=true;api.favorite=recentId(2);api.staleFavorite=true;api.reuseVariant=variant;
        if(variant>=7)api.recentLabel="Unique room, exact preview";
        MainWindow window(&api);window.show();
        auto btn=[&](const char *name){return window.findChild<QPushButton*>(name);};
        window.findChild<QLineEdit*>("serverUrl")->setText(QString("https://synthetic.invalid/reuse-%1").arg(variant));
        window.findChild<QLineEdit*>("deviceCode")->setText("synthetic-code");
        btn("enrollDevice")->click();btn("connectServer")->click();
        auto *favorites=window.findChild<QListWidget*>("favoriteRooms");
        auto *recent=window.findChild<QListWidget*>("recentRooms");
        if(variant>=7){
            btn("refreshRooms")->click();
            QVERIFY(recent->count()>=3);
            QCOMPARE(recent->item(2)->data(Qt::UserRole).toJsonObject().value("label").toString(),api.recentLabel);
        }
        QTest::mouseClick(favorites->viewport(),Qt::LeftButton,Qt::NoModifier,favorites->visualItemRect(favorites->item(0)).center());
        QCOMPARE(window.findChild<QWidget*>("favoriteChoicePanel")->isVisible(),variant>=4&&variant!=8);QVERIFY(!QApplication::activeModalWidget());
        if(variant>=4&&variant!=8){
            QVERIFY(window.findChild<QLabel*>("favoriteChoiceText")->text().contains(variant>=7?api.recentLabel:QStringLiteral("읽기 전용")));
            QCOMPARE(api.existingConfirmCalls,0);
            btn(variant==5?"favoriteChoiceCancel":"favoriteChoiceConfirm")->click();
        }
        const bool success=variant==1||variant==2||variant==4||variant==7;
        QCOMPARE(api.readCalls,success?1:0);QCOMPARE(api.existingConfirmCalls,variant==4||variant==6||variant==7||variant==9?1:0);
        QCOMPARE(api.favoriteCancelCalls,variant==5?1:0);
        QCOMPARE(api.favoriteConfirmCalls,0);if(variant<7)QVERIFY(!recent->isEnabled());QVERIFY(favorites->isEnabled());
        QCOMPARE(window.findChild<QPlainTextEdit*>("composeMessage")->isEnabled(),variant==1||variant==7);
        QCOMPARE(api.draftCalls,0);QCOMPARE(api.sendCalls,0);
    }
    void revalidateRecentAfterFavorite_data(){
        QTest::addColumn<int>("variant");
        QTest::newRow("exact-recent-write")<<1;
        QTest::newRow("stored-kind-mismatch")<<2;
        QTest::newRow("unknown-marker")<<3;
        QTest::newRow("actual-kind-mismatch")<<4;
        QTest::newRow("readonly-strong-marker")<<5;
        QTest::newRow("nonboolean-retention")<<6;
        QTest::newRow("stale-open-missing-receipt")<<7;
        QTest::newRow("stale-open-needs-current-kind")<<8;
        QTest::newRow("direct-keeps-durable-unknown")<<9;
    }
    void revalidateRecentAfterFavorite(){
        QFETCH(int,variant);FakeApi api;api.loggedIn=true;api.favorite=recentId(2);
        api.reuseVariant=1;api.retainRecent=true;api.writeEvidenceVariant=variant==7?1:variant;api.omitStaleOpenReceipt=variant==7;
        if(variant==9)api.favoriteStoredKind="unknown";
        api.recentLabel="Unique room, verified preview";
        MainWindow window(&api);window.show();
        auto btn=[&](const char *name){return window.findChild<QPushButton*>(name);};
        window.findChild<QLineEdit*>("serverUrl")->setText(QString("https://synthetic.invalid/revalidate-%1").arg(variant));
        window.findChild<QLineEdit*>("deviceCode")->setText("synthetic-code");
        btn("enrollDevice")->click();btn("connectServer")->click();
        auto *favorites=window.findChild<QListWidget*>("favoriteRooms");auto *recent=window.findChild<QListWidget*>("recentRooms");
        const auto previous=recent->item(2)->data(Qt::UserRole).toJsonObject();
        QTest::mouseClick(favorites->viewport(),Qt::LeftButton,Qt::NoModifier,favorites->visualItemRect(favorites->item(0)).center());
        const bool valid=variant==1||variant==7||variant==8||variant==9;
        QCOMPARE(api.readCalls,valid?1:0);QCOMPARE(recent->isEnabled(),valid);
        QVERIFY(!btn("toggleFavorite")->isEnabled());QVERIFY(!btn("rebindFavorite")->isEnabled());
        QCOMPARE(window.findChild<QPlainTextEdit*>("composeMessage")->isEnabled(),valid);
        if(valid){
            QCOMPARE(favorites->item(0)->data(Qt::UserRole).toJsonObject().value("kind"),QJsonValue(api.favoriteStoredKind));
            QCOMPARE(recent->item(2)->data(Qt::UserRole).toJsonObject(),previous);
            QTest::mouseClick(recent->viewport(),Qt::LeftButton,Qt::NoModifier,recent->visualItemRect(recent->item(2)).center());
            QCOMPARE(api.openCalls,1);QCOMPARE(api.chosen,recentId(2));QCOMPARE(api.readCalls,variant==1||variant==9?2:1);
            QCOMPARE(window.findChild<QPlainTextEdit*>("composeMessage")->isEnabled(),variant==1||variant==9);
            QCOMPARE(recent->isEnabled(),variant==1||variant==9);
            QVERIFY(!window.findChild<QWidget*>("favoriteChoicePanel")->isVisible());
        }
        QCOMPARE(api.explicitRefreshCalls,1);QCOMPARE(api.foregroundReadCalls,0);QCOMPARE(api.draftCalls,0);QCOMPARE(api.sendCalls,0);
    }
    void staleRecentOnlyCompositeUniqueRows(){
        FakeApi api;api.loggedIn=true;api.favorite=recentId(2);api.reuseVariant=1;api.retainRecent=true;api.writeEvidenceVariant=1;api.mixedStaleRows=true;
        MainWindow window(&api);window.show();auto btn=[&](const char *name){return window.findChild<QPushButton*>(name);};
        window.findChild<QLineEdit*>("serverUrl")->setText("https://synthetic.invalid/mixed-stale");
        window.findChild<QLineEdit*>("deviceCode")->setText("synthetic-code");
        btn("enrollDevice")->click();btn("connectServer")->click();
        auto *recent=window.findChild<QListWidget*>("recentRooms");auto *favorites=window.findChild<QListWidget*>("favoriteRooms");
        QStringList labels;
        for(int i=0;i<5;++i){QVERIFY(recent->item(i)->flags()&Qt::ItemIsEnabled);labels.append(recent->item(i)->text());}
        QTest::mouseClick(favorites->viewport(),Qt::LeftButton,Qt::NoModifier,favorites->visualItemRect(favorites->item(0)).center());
        QCOMPARE(api.readCalls,1);QVERIFY(recent->isEnabled());QCOMPARE(recent->count(),5);
        for(int i=0;i<5;++i){
            auto *item=recent->item(i);
            QCOMPARE(item->text(),labels.at(i));
            QCOMPARE(bool(item->flags()&Qt::ItemIsEnabled),i==2);
            QCOMPARE(bool(item->flags()&Qt::ItemIsSelectable),i==2);
            if(i!=2){
                QCOMPARE(item->data(Qt::UserRole).toJsonObject().value("can_open"),QJsonValue(false));
                QTest::mouseClick(recent->viewport(),Qt::LeftButton,Qt::NoModifier,recent->visualItemRect(item).center());
                recent->itemClicked(item); // exercise the dispatch guard even for a synthetic signal
                QCOMPARE(api.openCalls,0);QCOMPARE(api.readCalls,1);QVERIFY(recent->isEnabled());
            }
        }
        QVERIFY(!btn("toggleFavorite")->isEnabled());QVERIFY(!btn("rebindFavorite")->isEnabled());
        QTest::mouseClick(recent->viewport(),Qt::LeftButton,Qt::NoModifier,recent->visualItemRect(recent->item(2)).center());
        QCOMPARE(api.openCalls,1);QCOMPARE(api.readCalls,2);QCOMPARE(api.chosen,recentId(2));
        QVERIFY(window.findChild<QPlainTextEdit*>("composeMessage")->isEnabled());
        QCOMPARE(api.explicitRefreshCalls,1);QCOMPARE(api.foregroundReadCalls,0);QCOMPARE(api.draftCalls,0);QCOMPARE(api.sendCalls,0);
    }
    void explicitRecentFavoriteBinding_data(){
        QTest::addColumn<int>("variant");
        QTest::newRow("confirm")<<1;QTest::newRow("ordinary-open")<<0;
        QTest::newRow("bad-bound-kind")<<2;QTest::newRow("missing-marker")<<3;QTest::newRow("readonly-marker")<<4;
        QTest::newRow("expiry")<<5;QTest::newRow("auth-changed")<<6;QTest::newRow("dismiss")<<7;
        QTest::newRow("known-kind-missing-current")<<8;QTest::newRow("unknown-matching-current")<<9;
    }
    void explicitRecentFavoriteBinding(){
        QFETCH(int,variant);FakeApi api;api.loggedIn=true;api.favorite=recentId(2);api.staleFavorite=true;
        api.writeEvidenceVariant=variant;api.recentLabel="Unique room, <b>literal preview</b>";
        if(variant==9)api.favoriteStoredKind="unknown";
        MainWindow window(&api);window.show();
        auto btn=[&](const char *name){return window.findChild<QPushButton*>(name);};
        window.findChild<QLineEdit*>("serverUrl")->setText(QString("https://synthetic.invalid/bind-recent-%1").arg(variant));
        window.findChild<QLineEdit*>("deviceCode")->setText("synthetic-code");
        btn("enrollDevice")->click();btn("connectServer")->click();
        auto *recent=window.findChild<QListWidget*>("recentRooms");
        QTest::mouseClick(recent->viewport(),Qt::LeftButton,Qt::NoModifier,recent->visualItemRect(recent->item(2)).center());
        QVERIFY(window.findChild<QWidget*>("favoriteChoicePanel")->isVisible());QVERIFY(!QApplication::activeModalWidget());
        QCOMPARE(btn("favoriteChoiceConfirm")->text(),QStringLiteral("연결해 열기"));
        QCOMPARE(btn("favoriteChoiceCancel")->text(),QStringLiteral("일반 열기"));
        QVERIFY(window.findChild<QLabel*>("favoriteChoiceText")->text().contains("<b>literal preview</b>"));
        QVERIFY(btn("favoriteChoiceDismiss")->isVisible());
        QCOMPARE(window.findChild<QLabel*>("favoriteChoiceText")->textFormat(),Qt::PlainText);
        QCOMPARE(api.openCalls,0);QCOMPARE(api.bindRecentCalls,0);
        if(variant==5)QMetaObject::invokeMethod(window.findChild<QTimer*>("favoriteChoiceTimer"),"timeout");
        if(variant==6)api.setViewerToken("changed");
        btn(variant==7?"favoriteChoiceDismiss":variant==0?"favoriteChoiceCancel":"favoriteChoiceConfirm")->click();
        QVERIFY(!window.findChild<QWidget*>("favoriteChoicePanel")->isVisible());
        QCOMPARE(api.bindRecentCalls,(variant>=1&&variant<=4)||variant>=8?1:0);
        QCOMPARE(api.openCalls,variant==0?1:0);QCOMPARE(api.readCalls,variant<=1||variant==9?1:0);
        QCOMPARE(window.findChild<QPlainTextEdit*>("composeMessage")->isEnabled(),variant<=1||variant==9);
        if(variant==1||variant==9){
            QCOMPARE(api.bindRecentId,recentId(2));QCOMPARE(api.bindFavoriteId,SavedId);
            QCOMPARE(recent->item(2)->data(Qt::UserRole).toJsonObject().value("favorite_id"),QJsonValue(SavedId));
        }
        QCOMPARE(api.explicitRefreshCalls,1);QCOMPARE(api.foregroundReadCalls,0);QCOMPARE(api.draftCalls,0);QCOMPARE(api.sendCalls,0);
    }
    void recentBindingComposite_data(){
        QTest::addColumn<QString>("label");QTest::addColumn<bool>("offers");
        QTest::newRow("bare-title")<<QString("Unique room")<<false;
        QTest::newRow("wrong-prefix")<<QString("Other room, preview")<<false;
        QTest::newRow("member-count-only")<<QStringLiteral("Unique room, 12명")<<false;
        QTest::newRow("empty-remainder")<<QString("Unique room, , ")<<false;
        QTest::newRow("openchat-count-only")<<QStringLiteral("오픈채팅, Unique room, 15명")<<false;
        QTest::newRow("openchat-preview")<<QStringLiteral("오픈채팅, Unique room, 15명, preview")<<true;
        QTest::newRow("self-preview")<<QStringLiteral("나와의 채팅, Unique room, preview")<<true;
    }
    void recentBindingComposite(){
        QFETCH(QString,label);QFETCH(bool,offers);FakeApi api;api.loggedIn=true;api.favorite=recentId(2);api.staleFavorite=true;api.recentLabel=label;
        MainWindow window(&api);window.show();auto btn=[&](const char *name){return window.findChild<QPushButton*>(name);};
        window.findChild<QLineEdit*>("serverUrl")->setText("https://synthetic.invalid/composite-recent");
        window.findChild<QLineEdit*>("deviceCode")->setText("synthetic-code");
        btn("enrollDevice")->click();btn("connectServer")->click();
        auto *recent=window.findChild<QListWidget*>("recentRooms");
        QTest::mouseClick(recent->viewport(),Qt::LeftButton,Qt::NoModifier,recent->visualItemRect(recent->item(2)).center());
        QCOMPARE(window.findChild<QWidget*>("favoriteChoicePanel")->isVisible(),offers);
        if(offers)btn("favoriteChoiceDismiss")->click();
        QCOMPARE(api.openCalls,offers?0:1);QCOMPARE(api.bindRecentCalls,0);
        QCOMPARE(api.draftCalls,0);QCOMPARE(api.sendCalls,0);
    }
    void favoriteInlinePendingSafety_data(){
        QTest::addColumn<int>("variant");
        QTest::newRow("expire")<<0;QTest::newRow("viewer-token-cleared")<<1;QTest::newRow("disconnect")<<2;QTest::newRow("viewer-token-replaced")<<3;
    }
    void favoriteInlinePendingSafety(){
        QFETCH(int,variant);FakeApi api;api.loggedIn=true;api.favorite=recentId(2);api.staleFavorite=true;api.reuseVariant=4;
        MainWindow window(&api);window.show();
        auto btn=[&](const char *name){return window.findChild<QPushButton*>(name);};
        window.findChild<QLineEdit*>("serverUrl")->setText(QString("https://synthetic.invalid/pending-%1").arg(variant));
        window.findChild<QLineEdit*>("deviceCode")->setText("synthetic-code");
        btn("enrollDevice")->click();btn("connectServer")->click();
        auto *favorites=window.findChild<QListWidget*>("favoriteRooms");
        QTest::mouseClick(favorites->viewport(),Qt::LeftButton,Qt::NoModifier,favorites->visualItemRect(favorites->item(0)).center());
        auto *panel=window.findChild<QWidget*>("favoriteChoicePanel");QVERIFY(panel->isVisible());QVERIFY(!favorites->isEnabled());
        QCOMPARE(api.favoriteConfirmCalls,0);QCOMPARE(api.favoriteCancelCalls,0);
        if(variant==0)QMetaObject::invokeMethod(window.findChild<QTimer*>("favoriteChoiceTimer"),"timeout");
        if(variant==1){api.setViewerToken({});btn("favoriteChoiceConfirm")->click();}
        if(variant==2){QVERIFY(btn("disconnectServer")->isEnabled());btn("disconnectServer")->click();}
        if(variant==3){api.setViewerToken("new-synthetic-viewer");btn("favoriteChoiceConfirm")->click();}
        QVERIFY(!panel->isVisible());btn("favoriteChoiceConfirm")->click();
        QCOMPARE(api.favoriteConfirmCalls,0);QCOMPARE(api.favoriteCancelCalls,0);QCOMPARE(api.readCalls,0);QCOMPARE(api.sendCalls,0);
        if(variant!=2)QVERIFY(btn("refreshRooms")->isEnabled());
    }
    void sharedMigrationOverflowRemainsVisible(){
        FakeApi api;
        api.migratedFavoriteCount=21;
        MainWindow window(&api);window.show();
        window.findChild<QLineEdit*>("serverUrl")->setText("https://synthetic.invalid/shared-overflow");
        window.findChild<QLineEdit*>("deviceCode")->setText("synthetic-code");
        window.findChild<QPushButton*>("enrollDevice")->click();
        window.findChild<QPushButton*>("connectServer")->click();
        auto *favorites=window.findChild<QListWidget*>("favoriteRooms");
        auto *recent=window.findChild<QListWidget*>("recentRooms");
        QCOMPARE(favorites->count(),21);QCOMPARE(recent->count(),0);
        window.findChild<QPushButton*>("refreshRooms")->click();
        QCOMPARE(favorites->count(),21);
        QCOMPARE(favorites->item(20)->text(),QStringLiteral("★ Saved 20"));
        QCOMPARE(recent->count(),5);
        QVERIFY(!favorites->item(20)->data(Qt::UserRole).toJsonObject().value("can_open").toBool());
        QCOMPARE(api.openCalls,0);
    }
    void initialSavedFavoriteMetadata_data(){
        QTest::addColumn<int>("variant");
        QTest::newRow("valid")<<0;
        QTest::newRow("transport-failed")<<1;
        QTest::newRow("duplicate-id")<<2;
        QTest::newRow("live-binding")<<3;
        QTest::newRow("preview-label")<<4;
        QTest::newRow("extra-row-binding")<<5;
        QTest::newRow("extra-response-binding")<<6;
    }
    void initialSavedFavoriteMetadata(){
        QFETCH(int,variant);FakeApi api;api.favorite=recentId(2);api.initialFavoritesVariant=variant;
        MainWindow window(&api);window.show();
        auto btn=[&](const char *name){return window.findChild<QPushButton*>(name);};
        window.findChild<QLineEdit*>("serverUrl")->setText(QString("https://synthetic.invalid/initial-favorite-%1").arg(variant));
        window.findChild<QLineEdit*>("deviceCode")->setText("synthetic-code");
        btn("enrollDevice")->click();btn("connectServer")->click();
        auto *favorites=window.findChild<QListWidget*>("favoriteRooms");
        auto *recent=window.findChild<QListWidget*>("recentRooms");
        auto *listStatus=window.findChild<QLabel*>("recentListStatus");
        QCOMPARE(api.initialFavoritesCalls,1);QCOMPARE(api.statusCalls,1);
        QCOMPARE(favorites->count(),variant==0?1:0);QCOMPARE(recent->count(),0);
        QVERIFY(!recent->isEnabled());QVERIFY(!favorites->isEnabled());
        if(variant==0){
            QCOMPARE(favorites->item(0)->text(),QStringLiteral("★ Unique room"));
            QCOMPARE(favorites->item(0)->data(Qt::UserRole).toJsonObject().value("can_open").toBool(),false);
        }else QVERIFY(listStatus->text().contains(QStringLiteral("확인하지 못했습니다")));
        api.loggedIn=true;
        btn("refreshInstallation")->click();
        QCOMPARE(favorites->count(),1);QVERIFY(favorites->isEnabled());
        QCOMPARE(recent->count(),5);QCOMPARE(api.explicitRefreshCalls,1);QCOMPARE(api.foregroundReadCalls,0);
        QCOMPARE(api.legacyRoomReadCalls,0);QCOMPARE(api.favoriteOpenCalls,0);QCOMPARE(api.sendCalls,0);
        btn("refreshRooms")->click();QCOMPARE(recent->count(),5);QCOMPARE(favorites->count(),1);
        QCOMPARE(api.explicitRefreshCalls,2);
    }
    void initialRecentOneShot_data(){
        QTest::addColumn<int>("variant");
        QTest::newRow("logged-in-on-connect")<<0;QTest::newRow("delayed-login")<<1;
        QTest::newRow("initial-refresh-failure")<<2;QTest::newRow("manual-before-login")<<3;
        QTest::newRow("stale-status-auth")<<4;QTest::newRow("stale-refresh-auth")<<5;
        QTest::newRow("new-session")<<6;QTest::newRow("unknown-window")<<7;
        QTest::newRow("ambiguous-login-reason")<<8;QTest::newRow("server-send-busy")<<9;QTest::newRow("favorite-cleanup-busy")<<10;QTest::newRow("local-draft-busy")<<11;
    }
    void initialRecentOneShot(){
        QFETCH(int,variant);FakeApi api;api.favorite=recentId(2);
        api.loggedIn=variant!=1&&variant!=3&&variant!=11;api.windowState=variant==7?"unknown":"main";
        api.roomListFailure=variant==2;api.deferStatus=variant==4;api.deferRecent=variant==5;
        if(variant==8)api.loginReason="process_only";
        api.serverSendActive=variant==9;api.favoriteSearchActive=variant==10;
        MainWindow window(&api);window.show();auto btn=[&](const char *name){return window.findChild<QPushButton*>(name);};
        window.findChild<QLineEdit*>("serverUrl")->setText(QString("https://synthetic.invalid/initial-recent-%1").arg(variant));
        window.findChild<QLineEdit*>("deviceCode")->setText("synthetic-code");
        btn("enrollDevice")->click();btn("connectServer")->click();
        auto *recent=window.findChild<QListWidget*>("recentRooms");
        const bool deferred=variant==4||variant==5;
        const int first=variant==1||variant==3||variant==4||variant>=7?0:1;
        QCOMPARE(api.explicitRefreshCalls,first);
        if(deferred){
            api.setViewerToken("changed-session");
            if(variant==4){QVERIFY(bool(api.pendingStatusReply));api.deferStatus=false;api.pendingStatusReply();}
            else {QVERIFY(bool(api.pendingRecentReply));api.deferRecent=false;api.pendingRecentReply();}
            QCOMPARE(recent->count(),0);QVERIFY(!recent->isEnabled());
            QCOMPARE(api.explicitRefreshCalls,first);QCOMPARE(api.openCalls,0);QCOMPARE(api.sendCalls,0);return;
        }
        if(variant==11){
            auto *compose=window.findChild<QPlainTextEdit*>("composeMessage");
            compose->setPlainText("local unsent fixture");
            api.loggedIn=true;btn("refreshInstallation")->click();QCOMPARE(api.explicitRefreshCalls,0);
            compose->clear();btn("refreshInstallation")->click();QCOMPARE(api.explicitRefreshCalls,0);
            btn("refreshRooms")->click();QCOMPARE(api.explicitRefreshCalls,1);QCOMPARE(recent->count(),5);
            QCOMPARE(api.draftCalls,0);QCOMPARE(api.sendCalls,0);return;
        }
        if(variant==9||variant==10){
            QCOMPARE(recent->count(),0);QCOMPARE(api.explicitRefreshCalls,0);
            api.serverSendActive=api.favoriteSearchActive=false;
            btn("refreshInstallation")->click();QCOMPARE(api.explicitRefreshCalls,0);
            btn("refreshRooms")->click();QCOMPARE(api.explicitRefreshCalls,1);QCOMPARE(recent->count(),5);return;
        }
        if(variant==1||variant==3||variant==7||variant==8){
            QCOMPARE(recent->count(),0);
            if(variant==3)btn("refreshRooms")->click();
            api.loggedIn=true;api.windowState="main";api.loginReason="uia_verified";btn("refreshInstallation")->click();
            QCOMPARE(api.explicitRefreshCalls,1);
        }
        if(variant==2){
            QCOMPARE(recent->count(),0);api.roomListFailure=false;
        }else QCOMPARE(recent->count(),5);
        btn("refreshInstallation")->click();btn("refreshInstallation")->click();QCOMPARE(api.explicitRefreshCalls,1);
        if(variant==6){
            btn("disconnectServer")->click();QCOMPARE(recent->count(),0);
            btn("connectServer")->click();QCOMPARE(api.explicitRefreshCalls,2);
            btn("refreshInstallation")->click();QCOMPARE(api.explicitRefreshCalls,2);
        }else{
            btn("refreshRooms")->click();QCOMPARE(api.explicitRefreshCalls,2);
        }
        QCOMPARE(recent->count(),5);QCOMPARE(api.foregroundReadCalls,0);
        QCOMPARE(api.openCalls,0);QCOMPARE(api.draftCalls,0);QCOMPARE(api.sendCalls,0);
    }
    void initialStatusBootstrap_data(){
        QTest::addColumn<int>("variant");
        QTest::newRow("ready-no-extra-refresh")<<1;QTest::newRow("fallback-one-refresh")<<2;
        QTest::newRow("blocked-no-retry")<<3;QTest::newRow("consumed-no-retry")<<4;
        QTest::newRow("malformed-ready-no-retry")<<5;QTest::newRow("login-pending-then-ready")<<6;
        QTest::newRow("legacy-http405")<<7;QTest::newRow("stale-ready-auth")<<8;QTest::newRow("duplicate-ready-row")<<9;
    }
    void initialStatusBootstrap(){
        QFETCH(int,variant);FakeApi api;api.favorite=recentId(2);api.bootstrapVariant=variant;
        api.loggedIn=variant!=6;api.windowState="main";api.deferStatus=variant==8;
        MainWindow window(&api);window.show();auto btn=[&](const char *name){return window.findChild<QPushButton*>(name);};
        window.findChild<QLineEdit*>("serverUrl")->setText(QString("https://synthetic.invalid/bootstrap-%1").arg(variant));
        window.findChild<QLineEdit*>("deviceCode")->setText("synthetic-code");
        btn("enrollDevice")->click();btn("connectServer")->click();
        auto *recent=window.findChild<QListWidget*>("recentRooms");
        QCOMPARE(api.statusPostCalls,1);
        if(variant==8){
            QCOMPARE(recent->count(),0);api.setViewerToken("changed-session");api.deferStatus=false;api.pendingStatusReply();
            QCOMPARE(recent->count(),0);QVERIFY(!recent->isEnabled());QCOMPARE(api.explicitRefreshCalls,0);return;
        }
        if(variant==7){
            QCOMPARE(recent->count(),0);QCOMPARE(api.statusGetCalls,0);QCOMPARE(api.explicitRefreshCalls,0);
            btn("refreshInstallation")->click();QCOMPARE(api.statusGetCalls,1);QCOMPARE(api.statusPostCalls,1);
        }
        if(variant==6){
            QCOMPARE(recent->count(),0);QCOMPARE(api.explicitRefreshCalls,0);api.loggedIn=true;
            btn("refreshInstallation")->click();QCOMPARE(api.statusPostCalls,2);
        }
        const bool loaded=variant==1||variant==2||variant==6||variant==7;
        const int refreshes=variant==2||variant==7?1:0;
        QCOMPARE(recent->count(),loaded?5:0);QCOMPARE(api.explicitRefreshCalls,refreshes);
        const int posts=api.statusPostCalls,gets=api.statusGetCalls;
        btn("refreshInstallation")->click();btn("refreshInstallation")->click();
        QCOMPARE(api.statusPostCalls,posts);QCOMPARE(api.statusGetCalls,gets+2);QCOMPARE(api.explicitRefreshCalls,refreshes);
        btn("refreshRooms")->click();QCOMPARE(api.explicitRefreshCalls,refreshes+1);QCOMPARE(recent->count(),5);
        QCOMPARE(api.openCalls,0);QCOMPARE(api.draftCalls,0);QCOMPARE(api.sendCalls,0);
    }
    void manualRecentRefreshAndStaleList(){
        FakeApi api;api.loggedIn=true;api.windowState="main";api.favorite=recentId(2);
        MainWindow window(&api);window.show();
        const auto btn=[&](const char *name){return window.findChild<QPushButton*>(name);};
        window.findChild<QLineEdit*>("serverUrl")->setText("https://synthetic.invalid/manual-recent");
        window.findChild<QLineEdit*>("deviceCode")->setText("synthetic-code");
        btn("enrollDevice")->click();btn("connectServer")->click();
        auto *recent=window.findChild<QListWidget*>("recentRooms");
        auto *favorites=window.findChild<QListWidget*>("favoriteRooms");
        auto *listStatus=window.findChild<QLabel*>("recentListStatus");
        QCOMPARE(api.explicitRefreshCalls,1);QCOMPARE(api.foregroundReadCalls,0);QCOMPARE(api.legacyRoomReadCalls,0);
        QCOMPARE(recent->count(),5);QCOMPARE(favorites->count(),1);QCOMPARE(api.initialFavoritesCalls,1);
        btn("refreshInstallation")->click();QCOMPARE(api.explicitRefreshCalls,1);QCOMPARE(api.foregroundReadCalls,0);
        QCOMPARE(api.explicitRefreshCalls,1);QCOMPARE(recent->count(),5);QCOMPARE(favorites->count(),1);
        const QString display=recent->item(2)->text();
        QTest::mouseClick(recent->viewport(),Qt::LeftButton,Qt::NoModifier,recent->visualItemRect(recent->item(2)).center());
        QCOMPARE(api.openCalls,1);
        api.loggedIn=false;api.windowState="unknown";
        btn("refreshInstallation")->click();
        QCOMPARE(api.explicitRefreshCalls,1);QCOMPARE(api.foregroundReadCalls,0);
        QCOMPARE(recent->count(),5);QCOMPARE(favorites->count(),1);QCOMPARE(recent->item(2)->text(),display);
        QVERIFY(listStatus->text().contains(QStringLiteral("이전 목록")));
        QVERIFY(!recent->isEnabled());QVERIFY(!favorites->isEnabled());
        QVERIFY(!btn("toggleFavorite")->isEnabled());QVERIFY(!btn("rebindFavorite")->isEnabled());
        QVERIFY(recent->item(2)->data(Qt::UserRole).toJsonObject().value("id").toString().isEmpty());
        QTest::mouseClick(recent->viewport(),Qt::LeftButton,Qt::NoModifier,recent->visualItemRect(recent->item(2)).center());
        QCOMPARE(api.openCalls,1);QVERIFY(btn("refreshRooms")->isEnabled());
        // Both HTTP failure and a verified-unavailable response retain display, not tickets.
        api.roomListFailure=true;btn("refreshRooms")->click();QCOMPARE(recent->count(),5);QVERIFY(!recent->isEnabled());
        api.roomListFailure=false;api.roomListUnverified=true;btn("refreshRooms")->click();
        QCOMPARE(recent->count(),5);QVERIFY(!recent->isEnabled());
        // Explicit refresh can recover even while the last account-status read is unknown.
        api.roomListUnverified=false;btn("refreshRooms")->click();
        QCOMPARE(api.explicitRefreshCalls,4);QVERIFY(recent->isEnabled());
        QVERIFY(!recent->item(2)->data(Qt::UserRole).toJsonObject().value("id").toString().isEmpty());
        QTest::mouseClick(recent->viewport(),Qt::LeftButton,Qt::NoModifier,recent->visualItemRect(recent->item(2)).center());
        QCOMPARE(api.openCalls,2);QVERIFY(btn("toggleFavorite")->isEnabled());
        btn("toggleFavorite")->click();QCOMPARE(api.foregroundReadCalls,1);
        QCOMPARE(api.explicitRefreshCalls,4);QCOMPARE(api.legacyRoomReadCalls,0);
        btn("disconnectServer")->click();QCOMPARE(recent->count(),0);QCOMPARE(favorites->count(),0);
    }
    void recentMaximumFiveAndIndependentScroll(){
        FakeApi api;
        api.loggedIn=true;
        api.recentCount=12;
        api.migratedFavoriteCount=21;
        MainWindow window(&api);window.show();
        window.findChild<QLineEdit*>("serverUrl")->setText("https://synthetic.invalid/recent-five");
        window.findChild<QLineEdit*>("deviceCode")->setText("synthetic-code");
        window.findChild<QPushButton*>("enrollDevice")->click();
        window.findChild<QPushButton*>("connectServer")->click();
        auto *refresh=window.findChild<QPushButton*>("refreshRooms");
        auto *recent=window.findChild<QListWidget*>("recentRooms");
        auto *favorites=window.findChild<QListWidget*>("favoriteRooms");
        auto *status=window.findChild<QLabel*>("connectionStatus");
        refresh->click();
        QCoreApplication::processEvents();
        QCOMPARE(recent->count(),5);
        QCOMPARE(favorites->count(),21);
        QVERIFY(status->text().contains(QStringLiteral("5개 확인")));
        QVERIFY(recent->height()<=230);
        QCOMPARE(recent->verticalScrollBarPolicy(),Qt::ScrollBarAsNeeded);
        const auto windowSize=window.size();
        const auto listHeight=recent->height();
        recent->scrollToItem(recent->item(4),QAbstractItemView::PositionAtBottom);
        QVERIFY(recent->viewport()->rect().intersects(recent->visualItemRect(recent->item(4))));
        QCOMPARE(recent->item(4)->data(Qt::UserRole).toJsonObject().value("id").toString(),recentId(4));
        QCOMPARE(window.size(),windowSize);
        QCOMPARE(recent->height(),listHeight);
        QCOMPARE(api.openCalls,0);
        api.recentCount=3;
        refresh->click();
        QCOMPARE(recent->count(),3);
        QCOMPARE(favorites->count(),21);
        QVERIFY(status->text().contains(QStringLiteral("3개 확인")));
        QCOMPARE(window.size(),windowSize);
        QCOMPARE(api.openCalls,0);
    }
    void syntheticRoomSelectionDraftSendAndLock_data(){
        QTest::addColumn<bool>("switchRoom");
        QTest::newRow("single-send-lock") << false;
        QTest::newRow("room-changed-blocks-send") << true;
    }
    void syntheticRoomSelectionDraftSendAndLock(){
        QFETCH(bool,switchRoom);
        FakeApi api;api.loggedIn=true;
        MainWindow window(&api);
        window.show();
        auto btn=[&](const char *name){return window.findChild<QPushButton*>(name);};
        auto field=[&](const char *name){return window.findChild<QLineEdit*>(name);};
        auto *enroll=btn("enrollDevice");
        auto *connect=btn("connectServer");
        auto *code=field("deviceCode");
        QVERIFY(enroll && connect && code);
        field("serverUrl")->setText(switchRoom?"https://synthetic.invalid/wrong-room":"https://synthetic.invalid/qt-flow");
        code->setText("synthetic-code");
        enroll->click();
        QCOMPARE(api.calls,1);
        QVERIFY(code->text().isEmpty());
        connect->click();
        QCOMPARE(api.calls,5);
        QVERIFY(api.sessionBodyEmpty);
        auto *rooms=window.findChild<QListWidget*>("recentRooms");
        QVERIFY(rooms);QCOMPARE(rooms->count(),5);
        // All rows share the same label. Only the opaque selected row ID may be sent.
        QTest::mouseClick(rooms->viewport(),Qt::LeftButton,Qt::NoModifier,rooms->visualItemRect(rooms->item(2)).center());
        QVERIFY(!btn("openRoom"));
        QCOMPARE(api.chosen,recentId(2));QCOMPARE(api.openCalls,1);QCOMPARE(api.readCalls,1);
        QTest::mouseDClick(rooms->viewport(),Qt::LeftButton,Qt::NoModifier,rooms->visualItemRect(rooms->item(2)).center());
        QTest::mouseClick(rooms->viewport(),Qt::LeftButton,Qt::NoModifier,rooms->visualItemRect(rooms->item(2)).center());
        QCOMPARE(api.openCalls,1);
        QVERIFY(btn("toggleFavorite")->isEnabled());
        btn("toggleFavorite")->click();
        QCOMPARE(api.favorite,recentId(2));
        auto *favorites=window.findChild<QListWidget*>("favoriteRooms");
        QVERIFY(favorites);QCOMPARE(favorites->count(),1);
        QTest::mouseClick(favorites->viewport(),Qt::LeftButton,Qt::NoModifier,favorites->visualItemRect(favorites->item(0)).center());
        QVERIFY(!window.findChild<QWidget*>("favoriteChoicePanel")->isVisible());
        QVERIFY(!QApplication::activeModalWidget());
        QCOMPARE(api.chosen,SavedId);QCOMPARE(api.openCalls,1);QCOMPARE(api.favoriteConfirmCalls,0);QCOMPARE(api.readCalls,2);
        api.reuseVariant=1;
        QTest::mouseClick(favorites->viewport(),Qt::LeftButton,Qt::NoModifier,favorites->visualItemRect(favorites->item(0)).center());
        QCOMPARE(api.openCalls,1);QCOMPARE(api.favoriteConfirmCalls,0);QCOMPARE(api.readCalls,3);
        const auto incoming=window.findChildren<QWidget*>("incomingBubble");
        const auto outgoing=window.findChildren<QWidget*>("outgoingBubble");
        QCOMPARE(incoming.size(),1);QCOMPARE(outgoing.size(),1);
        QCOMPARE(window.findChildren<QLabel*>("bubbleTimestamp").size(),1);
        auto *compose=window.findChild<QPlainTextEdit*>("composeMessage");
        QVERIFY(compose && compose->isEnabled());
        // Return and keypad Enter insert LF, never send or stage.
        compose->setPlainText(QStringLiteral("첫 줄"));
        compose->moveCursor(QTextCursor::End);
        QTest::keyClick(compose,Qt::Key_Return);
        QTest::keyClick(compose,Qt::Key_Enter);
        QCOMPARE(compose->toPlainText(),QStringLiteral("첫 줄\n\n"));
        QCOMPARE(api.draftCalls,0);QCOMPARE(api.sendCalls,0);
        // Local clipboard text must be inspected before Qt normalizes it.
        const auto previous=compose->toPlainText();
        for(const auto &invalid:QStringList{QStringLiteral("a\rb"),QStringLiteral("a\tb"),
                  QStringLiteral("a")+QChar(0x7f)+QStringLiteral("b"),QStringLiteral("a\u2028b"),QStringLiteral("a\u00a0b")}){
            QApplication::clipboard()->setText(invalid);compose->paste();
            QCOMPARE(compose->toPlainText(),previous);
        }
        compose->clear();
        compose->setPlainText(QStringLiteral(" \n \n"));
        QVERIFY(!btn("inputDraft")->isEnabled());
        compose->setPlainText(QStringLiteral("😀").repeated(512));
        QVERIFY(btn("inputDraft")->isEnabled()); // 512 scalars, 1024 UTF-16 units
        compose->setPlainText(QStringLiteral("😀").repeated(513));
        QVERIFY(!btn("inputDraft")->isEnabled());
        compose->clear();
        QApplication::clipboard()->setText(QStringLiteral("한국어 👩‍💻\r\n\r\n마지막  \r\n"));
        compose->paste();
        const auto exactText=QStringLiteral("한국어 👩‍💻\n\n마지막  \n");
        QCOMPARE(compose->toPlainText(),exactText);
        QVERIFY(btn("inputDraft")->isEnabled());QVERIFY(!btn("sendMessage")->isEnabled());
        QCOMPARE(api.draftCalls,0);QCOMPARE(api.sendCalls,0);
        QTest::mouseClick(rooms->viewport(),Qt::LeftButton,Qt::NoModifier,rooms->visualItemRect(rooms->item(3)).center());
        QCOMPARE(api.openCalls,1);QCOMPARE(compose->toPlainText(),exactText);
        btn("inputDraft")->click();QCOMPARE(api.draftCalls,1);QCOMPARE(api.draftText,exactText);
        QVERIFY(btn("sendMessage")->isEnabled());QVERIFY(!btn("inputDraft")->isEnabled());
        QTest::keyClick(compose,Qt::Key_Return);QCOMPARE(api.sendCalls,0);QCOMPARE(compose->toPlainText(),exactText);
        QVERIFY(!rooms->isEnabled());QVERIFY(!favorites->isEnabled());
        QTest::mouseClick(rooms->viewport(),Qt::LeftButton,Qt::NoModifier,rooms->visualItemRect(rooms->item(4)).center());
        QCOMPARE(api.openCalls,1);
        if(switchRoom){
            api.wrongRoom=true;
            btn("refreshMessages")->click();
            QVERIFY(!btn("sendMessage")->isEnabled());
            btn("sendMessage")->click();
            QCOMPARE(api.sendCalls,0);
            return;
        }
        btn("sendMessage")->click();QCOMPARE(api.sendCalls,1);QCOMPARE(api.sentText,exactText);
        QVERIFY(!btn("sendMessage")->isEnabled());btn("sendMessage")->click();
        QCOMPARE(api.sendCalls,1);
        QVERIFY(btn("checkPending")->isEnabled());
    }

private:
    QTemporaryDir settings_;
};
QTEST_MAIN(DesktopTest)
#include "test_desktop.moc"
