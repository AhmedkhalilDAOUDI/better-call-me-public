/* Private, one-peer SIP audio transport. The supervisor owns transcription. */
#include <linphone/linphonecore.h>
#include <linphone/api/c-call.h>
#include <linphone/api/c-payload-type.h>
#include <linphone/api/c-account.h>
#include <linphone/api/c-factory.h>
#include <linphone/api/c-player.h>
#include <linphone/api/c-address.h>
#include <linphone/call_params.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <sys/stat.h>
#include <unistd.h>

static int use_pcmu(LinphoneCore *core) {
    bctbx_list_t *codecs=linphone_core_get_audio_payload_types(core);
    int available=0;
    for (bctbx_list_t *i=codecs;i;i=i->next) {
        LinphonePayloadType *p=i->data;
        const char *mime=linphone_payload_type_get_mime_type(p);
        int yes=mime && strcmp(mime,"PCMU")==0 && linphone_payload_type_get_clock_rate(p)==8000;
        linphone_payload_type_enable(p,yes);
        if (yes) available=1;
    }
    bctbx_list_free(codecs);
    return available;
}

#define CALLER "sip:caller@example.invalid"
#define RECIPIENT "sip:recipient@example.invalid"

static void tick(LinphoneCore *core) {
    struct timespec pause = {0, 20000000};
    linphone_core_iterate(core);
    nanosleep(&pause, NULL);
}

static int auth_matches(LinphoneCore *core) {
    const bctbx_list_t *accounts = linphone_core_get_account_list(core);
    LinphoneAccount *account = linphone_core_get_default_account(core);
    if (!accounts || accounts->next || !account) return 0;
    const LinphoneAccountParams *params = linphone_account_get_params(account);
    const LinphoneAddress *identity = linphone_account_params_get_identity_address(params);
    const char *user = identity ? linphone_address_get_username(identity) : NULL;
    const char *domain = identity ? linphone_address_get_domain(identity) : NULL;
    return user && domain && strcmp(user, "caller") == 0 && strcmp(domain, "sip.linphone.org") == 0;
}

static int same_peer(const LinphoneAddress *a, const LinphoneAddress *b) {
    return a && b && linphone_address_weak_equal(a,b);
}

static int accept_private(LinphoneCore *core, LinphoneCall *call, const LinphoneAddress *owner) {
    if (!same_peer(linphone_call_get_remote_address(call),owner)) {
        linphone_call_decline(call,LinphoneReasonDeclined);
        return 0;
    }
    LinphoneCallParams *params=linphone_core_create_call_params(core,call);
    if (!params) return -1;
    linphone_call_params_enable_video(params,FALSE);
    int code=linphone_call_accept_with_params(call,params);
    linphone_call_params_unref(params);
    return code==0 ? 1 : -1;
}

static LinphoneCall *wait_incoming(LinphoneCore *core, const LinphoneAddress *owner,
                                  const char *scratch, pid_t supervisor) {
    char marker[4096];
    if (snprintf(marker,sizeof(marker),"%s/inbound-ready",scratch) >= (int)sizeof(marker)) return NULL;
    FILE *ready=fopen(marker,"w");
    if (!ready) return NULL;
    fclose(ready);
    while (getppid()==supervisor) {
        tick(core);
        LinphoneCall *call=linphone_core_get_current_call(core);
        if (!call || linphone_call_get_state(call)!=LinphoneCallIncomingReceived) continue;
        int admitted=accept_private(core,call,owner);
        if (admitted) return admitted>0 ? call : NULL;
    }
    return NULL;
}

static double monotonic_seconds(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC,&t)) return 0;
    return (double)t.tv_sec+(double)t.tv_nsec/1e9;
}
/* Capture the receive offset at playback start, before the Python reader
   wakes. Do not seek to EOF on the controller side and lose the first words. */
static int mark_rx_offset(const char *scratch,int turn,const char *prefix) {
    char rx[4096],pending[4096],marker[4096];
    if (snprintf(rx,sizeof(rx),"%s/rx.wav",scratch)>=(int)sizeof(rx) ||
        snprintf(pending,sizeof(pending),"%s/play-pending.tmp",scratch)>=(int)sizeof(pending) ||
        snprintf(marker,sizeof(marker),"%s/%s-%d",scratch,prefix,turn)>=(int)sizeof(marker)) return 0;
    struct stat st;
    long long offset=stat(rx,&st)==0 && st.st_size>=44 ? (long long)st.st_size : 44;
    FILE *file=fopen(pending,"w");
    if (!file) return 0;
    fprintf(file,"%lld\n",offset);
    return fclose(file)==0 && rename(pending,marker)==0;
}
/* Shared with the offline two-endpoint test: one stop/next-turn transition. */
static int mark_playback(const char *scratch,int turn) {
    return mark_rx_offset(scratch,turn,"play");
}

static int playback_transition(LinphonePlayer *player,const char *scratch,int turn,
                               int *ticks,int *interrupted) {
    char cut[4096], played[4096];
    if (snprintf(cut,sizeof(cut),"%s/cut-%d",scratch,turn)>=(int)sizeof(cut) ||
        snprintf(played,sizeof(played),"%s/play-%d",scratch,turn)>=(int)sizeof(played)) return -1;
    *interrupted=access(cut,F_OK)==0;
    if (!*interrupted && (++*ticks<5 || linphone_player_get_state(player)==LinphonePlayerPlaying)) return 0;
    linphone_player_close(player);
    if (*interrupted) unlink(cut);
    unlink(played);
    return 1;
}

static int mark_listening(const char *scratch,int turn) {
    char ready[4096], marker[4096];
    if (snprintf(ready,sizeof(ready),"%s/listen-ready.tmp",scratch)>=(int)sizeof(ready) ||
        snprintf(marker,sizeof(marker),"%s/listen-%d",scratch,turn)>=(int)sizeof(marker)) return 0;
    if (!mark_rx_offset(scratch,turn,"listen-offset")) return 0;
    FILE *file=fopen(ready,"w");
    if (!file) return 0;
    fputs("8000 44 1\n",file);
    return fclose(file)==0 && rename(ready,marker)==0;
}

int main(int argc, char **argv) {
    int check = argc == 2 && strcmp(argv[1], "--check") == 0;
    int incoming = argc==7 && strcmp(argv[1],"--incoming")==0;
    if (!check && !incoming && ((argc != 5 && argc != 7) || strcmp(argv[1], "--chat") != 0)) return 2;
    int max_turns=argc==7 ? atoi(argv[5]) : 3;
    int max_seconds=argc==7 ? atoi(argv[6]) : 85;
    int uncapped = max_turns == 0 && max_seconds == 0;
    if (!uncapped && (max_turns<1 || max_turns>16 || max_seconds<10 || max_seconds>300)) return 2;
    pid_t supervisor=getppid();
    char conf[32768];
    if (check) {
        strcpy(conf, "[sip]\ndefault_proxy=-1\n[sound]\n");
    } else {
        size_t n = fread(conf, 1, sizeof(conf)-1, stdin);
        if (n == 0 || !feof(stdin) || memchr(conf, 0, n)) return 2;
        conf[n] = 0;
    }
    LinphoneFactory *factory = linphone_factory_get();
    if (!check) {
        linphone_factory_set_data_dir(factory, argv[4]);
        linphone_factory_set_cache_dir(factory, argv[4]);
        linphone_factory_set_download_dir(factory, argv[4]);
    }
    LinphoneConfig *configuration = linphone_config_new_from_buffer(conf);
    memset(conf, 0, sizeof(conf));
    if (!configuration) return 3;
    LinphoneCore *core = linphone_factory_create_core_with_config_3(factory, configuration, NULL);
    linphone_config_unref(configuration);
    if (!core) return 3;
    linphone_core_set_network_reachable(core, FALSE);
    linphone_core_set_use_files(core, TRUE);
    linphone_core_enable_video_capture(core, FALSE);
    linphone_core_enable_video_display(core, FALSE);
    linphone_core_set_play_file(core, NULL);
    char path[4096];
    if (!check) {
        if (snprintf(path,sizeof(path),"%s/rx.wav",argv[4]) >= (int)sizeof(path)) goto bad;
        linphone_core_set_record_file(core,path);
    } else linphone_core_set_record_file(core,NULL);
    int status = 4;
    if (check) {
        LinphoneAddress *a = linphone_factory_create_address(factory, RECIPIENT);
        if (a) {
            linphone_address_unref(a);
            puts("Offline probe: SDK loaded, fixed SIP address parsed. No call placed.");
            status = 0;
        }
        goto done;
    }
    if (!auth_matches(core)) goto done;
    linphone_core_set_root_ca(core, argv[3]);
    if (linphone_core_start(core) != 0) goto done;
    if (!use_pcmu(core)) goto stop;
    linphone_core_set_network_reachable(core, TRUE);
    LinphoneAccount *account = linphone_core_get_default_account(core);
    for (int i = 0; i < 500 && linphone_account_get_state(account) != LinphoneRegistrationOk; ++i) {
        if (linphone_account_get_state(account) == LinphoneRegistrationFailed) goto stop;
        tick(core);
    }
    if (linphone_account_get_state(account) != LinphoneRegistrationOk) goto stop;
    LinphoneAddress *dest = linphone_factory_create_address(factory, RECIPIENT);
    if (!dest) goto stop;
    LinphoneCall *call=NULL;
    if (incoming) {
        call=wait_incoming(core,dest,argv[4],supervisor);
    } else {
        LinphoneCallParams *params=linphone_core_create_call_params(core,NULL);
        if (params) {
            linphone_call_params_enable_video(params,FALSE);
            call=linphone_core_invite_address_with_params(core,dest,params);
            linphone_call_params_unref(params);
        }
    }
    linphone_address_unref(dest);
    if (!call) goto stop;
    linphone_call_ref(call);
    int started = 0, waiting = 0, turn = 0, playback_ticks = 0;
    LinphonePlayer *player = NULL;
    double end_at=monotonic_seconds()+35;
    while (getppid()==supervisor && (!end_at || monotonic_seconds()<end_at)) {
        tick(core);
        LinphoneCallState state = linphone_call_get_state(call);
        if (state == LinphoneCallEnd || state == LinphoneCallError || state == LinphoneCallReleased) break;
        if (state != LinphoneCallStreamsRunning) continue;
        if (!started) {
            const LinphoneCallParams *current=linphone_call_get_current_params(call);
            const LinphonePayloadType *codec=current ? linphone_call_params_get_used_audio_payload_type(current) : NULL;
            const char *mime=codec ? linphone_payload_type_get_mime_type(codec) : NULL;
            if (!mime || strcmp(mime,"PCMU") || linphone_payload_type_get_clock_rate(codec)!=8000) break;
            player = linphone_call_get_player(call);
            if (!player || linphone_player_open(player,argv[2]) != 0 || linphone_player_start(player) != 0) break;
            if (!mark_playback(argv[4],0)) break;
            if (incoming) {
                char marker[4096];
                if (snprintf(marker,sizeof(marker),"%s/inbound-connected",argv[4]) >= (int)sizeof(marker)) break;
                FILE *ready=fopen(marker,"w");
                if (!ready) break;
                fclose(ready);
            }
            started = 1;
            end_at=uncapped ? 0 : monotonic_seconds()+max_seconds;
            continue;
        }
        if (!waiting) {
            int interrupted=0;
            int transition=playback_transition(player,argv[4],turn,&playback_ticks,&interrupted);
            if (transition<0) break;
            if (!transition) continue;
            if (!uncapped && turn>=max_turns) break;
            if (!mark_listening(argv[4],++turn)) break;
            waiting = 1;
        } else {
            snprintf(path,sizeof(path),"%s/reply-%d.wav",argv[4],turn);
            if (access(path,R_OK) != 0) continue;
            if (linphone_player_open(player,path) != 0 || linphone_player_start(player) != 0) break;
            playback_ticks = 0;
            waiting = 0;
            if (!mark_playback(argv[4],turn)) break;
        }
    }
    LinphoneCallState end = linphone_call_get_state(call);
    if (end != LinphoneCallEnd && end != LinphoneCallError && end != LinphoneCallReleased)
        linphone_call_terminate(call);
    linphone_call_unref(call);
    status = started ? 0 : 5;
stop:
    linphone_core_stop(core);
done:
    linphone_core_unref(core);
    return status;
bad:
    linphone_core_unref(core);
    return 2;
}
