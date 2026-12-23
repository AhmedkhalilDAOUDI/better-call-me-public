/* Private one-recipient SIP greeting spike. This does not record or transcribe audio. */
#include <linphone/linphonecore.h>
#include <linphone/api/c-call.h>
#include <linphone/api/c-call-stats.h>
#include <linphone/api/c-account.h>
#include <linphone/api/c-factory.h>
#include <linphone/api/c-player.h>
#include <linphone/api/c-address.h>
#include <linphone/call_params.h>
#include <linphone/error_info.h>
#include <stdio.h>
#include <stdint.h>
#include <inttypes.h>
#include <stdatomic.h>
#include "briefing_playback.h"
#include <string.h>
#include <time.h>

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

static atomic_int eof_reached;
static void on_eof(LinphonePlayer *player) {
    (void)player;
    atomic_store(&eof_reached, 1);
}

static int64_t monotonic_ms(void) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now)) return 0;
    return (int64_t)now.tv_sec * 1000 + now.tv_nsec / 1000000;
}

struct audio_counters { int available; uint64_t sent, received; };
static struct audio_counters sample_audio(LinphoneCall *call) {
    LinphoneCallStats *stats = linphone_call_get_audio_stats(call);
    if (!stats) return (struct audio_counters){0};
    struct audio_counters result = {1, linphone_call_stats_get_rtp_packet_sent(stats),
                                      linphone_call_stats_get_rtp_packet_recv(stats)};
    linphone_call_stats_unref(stats);
    return result;
}

static void playback_rtp(struct audio_counters start, struct audio_counters tail, struct audio_counters eof,
                         struct audio_counters last, int64_t last_ms) {
    if (!start.available || !last.available) {
        puts("Playback RTP local=unavailable remote_playback=unverified.");
        return;
    }
    if (last.sent < start.sent || last.received < start.received) {
        puts("Playback RTP local=counter_reset remote_playback=unverified.");
        return;
    }
    printf("Playback RTP local=sampled sampled_ms=%" PRId64 " tx_packets=%" PRIu64 " rx_packets=%" PRIu64,
           last_ms, last.sent - start.sent, last.received - start.received);
    if (tail.available && eof.available && eof.sent >= tail.sent)
        printf(" tx_last_two_seconds=%" PRIu64, eof.sent-tail.sent);
    if (eof.available && eof.sent >= start.sent && last.sent >= eof.sent)
        printf(" tx_to_eof=%" PRIu64 " tx_after_eof=%" PRIu64, eof.sent - start.sent, last.sent - eof.sent);
    puts(" remote_playback=unverified.");
}

int main(int argc, char **argv) {
    int check = argc == 2 && strcmp(argv[1], "--check") == 0;
    if (!check && (argc != 5 || strcmp(argv[1], "--greet") != 0)) return 2;
    int expected = check ? 0 : briefing_wav_ms(argv[2]);
    if (!check && expected <= 0) { puts("Playback result=invalid_wav."); return 2; }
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
    linphone_core_set_record_file(core, NULL);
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
    linphone_core_set_network_reachable(core, TRUE);
    LinphoneAccount *account = linphone_core_get_default_account(core);
    for (int i = 0; i < 500 && linphone_account_get_state(account) != LinphoneRegistrationOk; ++i) {
        if (linphone_account_get_state(account) == LinphoneRegistrationFailed) goto stop;
        tick(core);
    }
    if (linphone_account_get_state(account) != LinphoneRegistrationOk) goto stop;
    LinphoneAddress *dest = linphone_factory_create_address(factory, RECIPIENT);
    if (!dest) goto stop;
    LinphoneCallParams *params = linphone_core_create_call_params(core, NULL);
    if (!params) { linphone_address_unref(dest); goto stop; }
    linphone_call_params_enable_video(params, FALSE);
    LinphoneCall *call = linphone_core_invite_address_with_params(core, dest, params);
    linphone_call_params_unref(params);
    linphone_address_unref(dest);
    if (!call) {
        puts("Playback result=invite_failed.");
        goto stop;
    }
    linphone_call_ref(call);
    LinphonePlayer *player = NULL;
    LinphonePlayerCbs *callbacks = NULL;
    int64_t answer_deadline = monotonic_ms() + 36000;
    int64_t played_at = 0, eof_at = 0;
    int position = 0;
    int64_t sampled_at = 0;
    struct audio_counters baseline = {0}, tail = {0}, at_eof = {0}, latest = {0};
    const char *result = "answer_timeout";
    int completed = 0;
    for (;;) {
        tick(core);
        int64_t now = monotonic_ms();
        LinphoneCallState state = linphone_call_get_state(call);
        if (state == LinphoneCallEnd || state == LinphoneCallError || state == LinphoneCallReleased) {
            result = played_at ? "sip_ended_during_playback" : "sip_ended_before_playback";
            break;
        }
        if (!played_at && now >= answer_deadline) break;
        if (!played_at && state == LinphoneCallStreamsRunning) {
            player = linphone_call_get_player(call);
            if (!player || linphone_player_open(player, argv[2]) != 0) {
                result = "player_open_failed";
                break;
            }
            callbacks = linphone_factory_create_player_cbs(factory);
            if (!callbacks) {
                result = "player_callback_failed";
                break;
            }
            linphone_player_cbs_set_eof_reached(callbacks, on_eof);
            linphone_player_add_callbacks(player, callbacks);
            baseline = sample_audio(call);
            if (linphone_player_start(player) != 0) {
                result = "player_start_failed";
                break;
            }
            played_at = now;
            printf("Playback started expected_ms=%d.\n", expected);
            fflush(stdout);
        }
        if (played_at) {
            int current = linphone_player_get_current_position(player);
            if (current > position) position = current;
            if (!eof_at && atomic_load(&eof_reached)) {
                eof_at = now;
                at_eof = sample_audio(call);
            }
            if (!sampled_at || now - sampled_at >= 250 || (eof_at && now-eof_at >= BRIEFING_DRAIN_MS)) {
                struct audio_counters observed = sample_audio(call);
                if (observed.available) {
                    latest = observed; sampled_at = now;
                    if (!tail.available && now-played_at >= (expected > 2000 ? expected-2000 : 0))
                        tail = observed;
                }
            }
            enum briefing_decision decision = briefing_progress(expected, now-played_at,
                eof_at ? eof_at-played_at : -1,
                linphone_player_get_state(player) == LinphonePlayerPlaying);
            if (decision == BRIEFING_COMPLETE) {
                completed = 1;
                result = "complete";
                break;
            }
            if (decision == BRIEFING_EARLY_EOF || decision == BRIEFING_STOPPED || decision == BRIEFING_STALLED) {
                result = decision == BRIEFING_EARLY_EOF ? "early_eof" :
                         decision == BRIEFING_STOPPED ? "player_stopped_without_eof" : "playback_timeout";
                break;
            }
        }
    }
    LinphoneCallState end = linphone_call_get_state(call);
    const LinphoneErrorInfo *error = linphone_call_get_error_info(call);
    printf("Playback result=%s expected_ms=%d elapsed_ms=%lld position_ms=%d eof=%d sip_state=%d sip_reason=%d sip_code=%d.\n",
        result, expected, (long long)(played_at ? monotonic_ms()-played_at : 0),
        position, atomic_load(&eof_reached), (int)end, (int)linphone_call_get_reason(call),
        error ? linphone_error_info_get_protocol_code(error) : 0);
    if (played_at) playback_rtp(baseline, tail, at_eof, latest, sampled_at ? sampled_at-played_at : 0);
    fflush(stdout);
    if (callbacks) {
        linphone_player_remove_callbacks(player, callbacks);
        linphone_player_cbs_unref(callbacks);
    }
    if (end != LinphoneCallEnd && end != LinphoneCallError && end != LinphoneCallReleased)
        linphone_call_terminate(call);
    linphone_call_unref(call);
    status = completed ? 0 : 5;
stop:
    linphone_core_stop(core);
done:
    linphone_core_unref(core);
    return status;
}
