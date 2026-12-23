/* Two local lab SIP endpoints using a fixture, never credentials or real calls. */
#include <linphone/linphonecore.h>
#include <linphone/api/c-factory.h>
#include <linphone/api/c-call.h>
#include <linphone/api/c-payload-type.h>
#include <linphone/api/c-call-log.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <stdatomic.h>
#include "briefing_playback.h"

static atomic_int fixture_eof;
static void fixture_reached_eof(LinphonePlayer *player) {
    (void)player;
    atomic_store(&fixture_eof,1);
}

#define main bcm_duplex_main
#include "duplex.c"
#undef main

static LinphoneCore *endpoint(const char *role, const char *play, const char *record) {
    char config[512];
    snprintf(config,sizeof(config),"[sip]\ndefault_proxy=-1\ncontact=sip:%s@127.0.0.1\nguess_hostname=0\nbind_address=127.0.0.1\nsip_port=-1\nsip_tcp_port=0\nsip_tls_port=0\nipv6_enabled=0\n",role);
    LinphoneConfig *cfg=linphone_config_new_from_buffer(config);
    LinphoneFactory *f=linphone_factory_get();
    LinphoneCore *c=linphone_factory_create_core_with_config_3(f,cfg,NULL);
    linphone_config_unref(cfg);
    if (!c) return NULL;
    linphone_core_enable_ipv6(c,FALSE);
    linphone_core_enable_video_capture(c,FALSE);
    linphone_core_enable_video_display(c,FALSE);
    linphone_core_set_audio_port(c,-1);
    linphone_core_set_use_files(c,TRUE);
    linphone_core_set_play_file(c,play);
    linphone_core_set_record_file(c,record);
    if (linphone_core_start(c)!=0) { linphone_core_unref(c); return NULL; }
    if (!use_pcmu(c)) { linphone_core_stop(c);linphone_core_unref(c);return NULL; }
    linphone_core_set_network_reachable(c,TRUE);
    return c;
}

static void iterate(LinphoneCore *a,LinphoneCore *b) {
    struct timespec t={0,20000000};
    linphone_core_iterate(a); linphone_core_iterate(b); nanosleep(&t,NULL);
}
int main(int argc,char **argv) {
    int barge=argc==6 && !strcmp(argv[4],"--barge");
    if (!barge && argc!=4 && argc!=5) return 2;
    int reject=argc==5 && !strcmp(argv[4],"--reject");
    int cut=argc==5 && !strcmp(argv[4],"--briefing-early-hangup");
    int briefing=cut || (argc==5 && !strcmp(argv[4],"--briefing"));
    if (argc==5 && !reject && !briefing) return 2;
    int fixture_ms=(briefing || barge) ? briefing_wav_ms(argv[1]) : 0;
    if ((briefing || barge) && (fixture_ms<2000 || fixture_ms>4000)) return 2;
    LinphoneFactory *factory=linphone_factory_get();
    linphone_factory_set_data_dir(factory,argv[3]);
    linphone_factory_set_cache_dir(factory,argv[3]);
    char rx[4096], reply[4096];
    if (snprintf(rx,sizeof(rx),"%s/rx.wav",argv[3])>=(int)sizeof(rx) ||
        snprintf(reply,sizeof(reply),"%s/reply-1.wav",argv[3])>=(int)sizeof(reply)) return 2;
    LinphoneCore *from=endpoint("fixture",(briefing || barge) ? NULL : argv[1],barge ? rx : NULL);
    LinphoneCore *to=endpoint("receiver",barge ? argv[5] : NULL,argv[2]);
    if (!from||!to) return 3;
    LinphoneTransports *used=linphone_core_get_transports_used(to);
    int udp=linphone_transports_get_udp_port(used);
    linphone_transports_unref(used);
    if (udp<1) return 3;
    char uri[80];snprintf(uri,sizeof(uri),"sip:receiver@127.0.0.1:%d;transport=udp",udp);
    LinphoneCall *sent=linphone_core_invite(from,uri);
    if (!sent) return 4;
    linphone_call_ref(sent);
    LinphoneAddress *owner=linphone_factory_create_address(factory,reject?"sip:other@127.0.0.1":"sip:fixture@127.0.0.1");
    int accepted=0, declined=0, established=0, steady=0, sent_hangup=0, seen_hangup=0;
    int drain_ticks=0, playback_ticks=0, barge_cut=0, barge_turn=0;
    LinphonePlayer *fixture=NULL;
    LinphonePlayerCbs *fixture_cbs=NULL;
    for (int i=0;i<400;++i) {
        iterate(from,to);
        LinphoneCall *received=linphone_core_get_current_call(to);
        if (!accepted && received && linphone_call_get_state(received)==LinphoneCallIncomingReceived) {
            int result=accept_private(to,received,owner);
            if (result==0 && reject) { declined=1; break; }
            if (result!=1 || reject) break;
            accepted=1;
        }
        LinphoneCallState sender_state=linphone_call_get_state(sent);
        if (sender_state==LinphoneCallEnd || sender_state==LinphoneCallError || sender_state==LinphoneCallReleased) {
            seen_hangup=1;
            break;
        }
        if (sender_state==LinphoneCallStreamsRunning) {
            established=1;
            ++steady;
            if (!briefing && !barge && steady>=180) break;
            if (briefing && steady==1) {
                fixture=linphone_call_get_player(sent);
                if (!fixture || linphone_player_open(fixture,argv[1])!=0) break;
                fixture_cbs=linphone_factory_create_player_cbs(factory);
                if (!fixture_cbs) break;
                linphone_player_cbs_set_eof_reached(fixture_cbs,fixture_reached_eof);
                linphone_player_add_callbacks(fixture,fixture_cbs);
                if (linphone_player_start(fixture)!=0) break;
            }
            if (barge && steady==1) {
                fixture=linphone_call_get_player(sent);
                if (!fixture || linphone_player_open(fixture,argv[1])!=0 ||
                    linphone_player_start(fixture)!=0 || !mark_playback(argv[3],0)) break;
            }
            if (barge && barge_turn==0) {
                int transition=playback_transition(fixture,argv[3],0,&playback_ticks,&barge_cut);
                if (transition<0 || (transition==1 && !mark_listening(argv[3],1))) break;
                if (transition==1) barge_turn=1;
            } else if (barge && barge_turn==1) {
                if (!barge_cut && ++drain_ticks>=25) break;
                if (barge_cut && access(reply,R_OK)==0) {
                    if (linphone_player_open(fixture,reply)!=0 || linphone_player_start(fixture)!=0) break;
                    barge_turn=2;
                    drain_ticks=0;
                }
            } else if (barge && barge_turn==2 && ++drain_ticks>=85) {
                barge_turn=3;
                break;
            }
            if (cut && steady==55 && received)
                sent_hangup=linphone_call_terminate(received)==0;
            if (briefing && atomic_load(&fixture_eof) && ++drain_ticks>=BRIEFING_DRAIN_MS/20) break;
        }
    }
    if (fixture_cbs) {
        linphone_player_remove_callbacks(fixture,fixture_cbs);
        linphone_player_cbs_unref(fixture_cbs);
    }
    linphone_address_unref(owner);
    linphone_call_terminate(sent);linphone_call_unref(sent);
    for(int i=0;i<18;++i) iterate(from,to);
    linphone_core_stop(from);linphone_core_stop(to);
    linphone_core_unref(from);linphone_core_unref(to);
    if (barge) {
        printf("Barge fixture established=%d cut=%d next_turn=%d.\n",established,barge_cut,barge_turn);
        return established && (barge_cut ? barge_turn==3 : barge_turn==1) ? 0 : 5;
    }
    if (briefing) {
        int eof=atomic_load(&fixture_eof);
        printf("Briefing fixture established=%d eof=%d receiver_hangup=%d sender_observed_end=%d.\n",
               established,eof,sent_hangup,seen_hangup);
        return established && (cut ? sent_hangup && seen_hangup && !eof : eof && drain_ticks>=BRIEFING_DRAIN_MS/20) ? 0 : 5;
    }
    if (reject) {
        if (declined && !established) puts("Unenrolled caller declined before media.");
        return declined && !established ? 0 : 5;
    }
    puts(established?"Loopback RTP session ran.":"Loopback session did not establish.");
    return established?0:5;
}
