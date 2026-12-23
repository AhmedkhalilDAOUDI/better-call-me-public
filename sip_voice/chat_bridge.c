/* Liblinphone text transport. Only verified encrypted owner messages cross the pipe. */
#include <linphone/linphonecore.h>
#include <linphone/api/c-account.h>
#include <linphone/api/c-address.h>
#include <linphone/api/c-chat-message.h>
#include <linphone/api/c-chat-room.h>
#include <linphone/api/c-factory.h>
#include <linphone/api/c-chat-params.h>
#include <linphone/api/c-content.h>
#include <sys/stat.h>
#include <linphone/api/c-conference-params.h>
#include <linphone/api/c-participant.h>
#include <fcntl.h>
#include <ctype.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

enum { CAP=4096, FRAME=CAP*2+32, OUT=8 };
typedef struct { LinphoneChatMessage *message; unsigned long ticket; double started; int media,previous; } Sending;
typedef struct {
    LinphoneAddress *owner, *group, *other;
    LinphoneChatRoom *rooms[2];
    LinphoneChatRoom *dm;
    char probe[80];
    int probe_mode;
    int opener;
    int room_check;
    int owner_dm;
    Sending sends[OUT];
    const char *private_dir;
} Bridge;

static int member_count(LinphoneChatRoom *room, Bridge *b, int expected) {
    int owner=0,other=0,count=0;
    bctbx_list_t *members=linphone_chat_room_get_participants(room);
    for (bctbx_list_t *p=members;p;p=p->next) {
        const LinphoneAddress *address=linphone_participant_get_address(p->data);
        if (!address) { count+=3; continue; }
        owner+=linphone_address_weak_equal(address,b->owner);
        other+=b->other && linphone_address_weak_equal(address,b->other);
        count++;
    }
    bctbx_list_free_with_data(members,(void (*)(void *))linphone_participant_unref);
    return count==expected && owner==1 && other==expected-1;
}

static int direct_room(LinphoneChatRoom *room, Bridge *b) {
    return (linphone_chat_room_get_capabilities(room)&LinphoneChatRoomCapabilitiesOneToOne)
           && member_count(room,b,1);
}

static int route(LinphoneChatRoom *room, Bridge *b) {
    LinphoneChatRoomSecurityLevel security=linphone_chat_room_get_security_level(room);
    const LinphoneAddress *peer=linphone_chat_room_get_peer_address(room);
    if (direct_room(room,b)) {
        if (security==LinphoneChatRoomSecurityLevelSafe) return 0;
        const LinphoneAddress *expected=b->dm ? linphone_chat_room_get_peer_address(b->dm) : NULL;
        return b->owner_dm && security==LinphoneChatRoomSecurityLevelEncrypted &&
               peer && expected && linphone_address_weak_equal(peer,expected) ? 0 : -1;
    }
    if (security!=LinphoneChatRoomSecurityLevelSafe) return -1;
    return b->group && peer && linphone_address_weak_equal(peer,b->group) && member_count(room,b,2) ? 1 : -1;
}

static LinphoneChatRoom *start_room(LinphoneCore *core, Bridge *b) {
    LinphoneConferenceParams *p=linphone_core_create_conference_params_2(core,NULL);
    if (!p) return NULL;
    linphone_conference_params_enable_audio(p,FALSE);
    linphone_conference_params_enable_video(p,FALSE);
    linphone_conference_params_enable_chat(p,TRUE);
    linphone_conference_params_set_subject(p,"Private chat");
    linphone_conference_params_enable_group(p,FALSE);
    linphone_conference_params_set_account(p,linphone_core_get_default_account(core));
    LinphoneChatParams *chat=linphone_conference_params_get_chat_params(p);
    if (!chat) { linphone_conference_params_unref(p); return NULL; }
    linphone_chat_params_set_backend(chat,LinphoneChatRoomBackendFlexisipChat);
    linphone_chat_params_set_encryption_backend(chat,LinphoneChatRoomEncryptionBackendLime);
    bctbx_list_t *peers=bctbx_list_append(NULL,b->owner);
    LinphoneChatRoom *room=linphone_core_search_chat_room_2(core,p,NULL,NULL,peers);
    if (!room) room=linphone_core_create_chat_room_7(core,p,peers);
    bctbx_list_free(peers);
    linphone_conference_params_unref(p);
    return room ? linphone_chat_room_ref(room) : NULL;
}

static void hexout(const unsigned char *p) {
    while (*p) printf("%02x",*p++);
}

static void receive(LinphoneCore *core, LinphoneChatRoom *room, LinphoneChatMessage *m) {
    Bridge *b=linphone_core_get_user_data(core);
    const LinphoneAddress *from=linphone_chat_message_get_from_address(m);
    if (!from || !linphone_address_weak_equal(from,b->owner)) return;
    if (b->probe_mode) {
        const char *text=linphone_chat_message_get_utf8_text(m);
        if (!*b->probe || !text || strcmp(text,b->probe) || !direct_room(room,b) ||
            linphone_chat_room_get_security_level(room)<LinphoneChatRoomSecurityLevelEncrypted) return;
        b->probe[0]=0;
        LinphoneChatMessage *reply=linphone_chat_room_create_message_from_utf8(room,"Sonia here. Your encrypted Linphone test message reached my Mac.");
        if (reply) {
            linphone_chat_message_send(reply);
            linphone_chat_message_unref(reply);
            puts("BCM_PROBE_RECEIVED"); fflush(stdout);
        }
        return;
    }
    int index=route(room,b);
    if (index<0) return;
    const char *body=linphone_chat_message_get_utf8_text(m),*id=linphone_chat_message_get_message_id(m);
    if (!body || !*body || strlen(body)>CAP || !id || !*id || strlen(id)>256) return;
    if (room!=b->rooms[index]) {
        if (b->rooms[index]) linphone_chat_room_unref(b->rooms[index]);
        b->rooms[index]=linphone_chat_room_ref(room);
    }
    printf("BCM_MSG %d ",index); hexout((const unsigned char *)id);
    putchar(' '); hexout((const unsigned char *)body); putchar('\n'); fflush(stdout);
}

static int nibble(int c) {
    if(c>='0' && c<='9') return c-'0';
    if(c>='a' && c<='f') return c-'a'+10;
    return -1;
}

static double now(void) {
    struct timespec t={0};
    if (clock_gettime(CLOCK_MONOTONIC,&t)) return 0;
    return (double)t.tv_sec+t.tv_nsec/1e9;
}

static void receipt(unsigned long ticket,const char *status) {
    printf("BCM_ACK %lu %s\n",ticket,status); fflush(stdout);
}

static void check_sends(Bridge *b) {
    for (int i=0;i<OUT;i++) {
        Sending *o=&b->sends[i];
        if (!o->message) continue;
        LinphoneChatMessageState state=linphone_chat_message_get_state(o->message);
        const char *status=NULL;
        if (o->media && o->previous!=(int)state) {
            printf("BCM_MEDIA %lu %d\n",o->ticket,(int)state); fflush(stdout);
            o->previous=(int)state;
        }
        if (state==LinphoneChatMessageStateDelivered || state==LinphoneChatMessageStateDeliveredToUser ||
            state==LinphoneChatMessageStateDisplayed) status="accepted";
        else if (state==LinphoneChatMessageStateNotDelivered || state==LinphoneChatMessageStateFileTransferError) status="failed";
        else if (now()-o->started>24) status="uncertain";
        if (!status) continue;
        if (o->media && state==LinphoneChatMessageStateFileTransferInProgress)
            linphone_chat_message_cancel_file_transfer(o->message);
        receipt(o->ticket,status);
        linphone_chat_message_unref(o->message);
        o->message=NULL;
    }
}

static LinphoneChatMessage *voice_note(Bridge *b,LinphoneChatRoom *room,const char *payload) {
    if (strlen(payload)<18 || payload[16]!=' ') return NULL;
    for(int i=0;i<16;i++) if(nibble(payload[i])<0) return NULL;
    char *end=NULL;
    unsigned long duration=strtoul(payload+17,&end,10);
    if (*end || duration<60 || duration>32000) return NULL;
    char file[4096];
    if (snprintf(file,sizeof(file),"%s/voice-%.16s.wav",b->private_dir,payload)>=(int)sizeof(file)) return NULL;
    struct stat st;
    if (lstat(file,&st) || !S_ISREG(st.st_mode) || st.st_uid!=getuid() || (st.st_mode&077) ||
        st.st_size<2044 || st.st_size>1024044) return NULL;
    LinphoneContent *c=linphone_factory_create_content_from_file(linphone_factory_get(),file);
    if (!c) return NULL;
    linphone_content_set_type(c,"audio");
    linphone_content_set_subtype(c,"wav");
    linphone_content_add_content_type_parameter(c,"voice-recording","yes");
    linphone_content_set_name(c,"Sonia.wav");
    linphone_content_set_file_duration(c,(int)duration);
    linphone_content_set_size(c,(size_t)st.st_size);
    LinphoneChatMessage *m=linphone_content_is_voice_recording(c) ?
        linphone_chat_room_create_file_transfer_message(room,c) : NULL;
    linphone_content_unref(c);
    return m;
}

static void respond(Bridge *b,const char *frame) {
    if ((frame[0]!='0' && frame[0]!='1') || frame[1]!=' ') return;
    int index=frame[0]-'0';
    char *end=NULL;
    if (!isdigit((unsigned char)frame[2])) return;
    unsigned long ticket=strtoul(frame+2,&end,10);
    if (!ticket || *end!=' ') return;
    const char *payload=end+1;
    LinphoneChatRoom *room=index==0 && b->dm ? b->dm : b->rooms[index];
    if (!room || route(room,b)!=index || linphone_chat_room_get_state(room)!=LinphoneChatRoomStateCreated) {
        receipt(ticket,"failed");return;
    }
    int slot=0;
    while (slot<OUT && b->sends[slot].message) ++slot;
    if (slot==OUT) { receipt(ticket,"failed");return; }
    LinphoneChatMessage *m=NULL;
    int media=payload[0]=='V' && payload[1]==' ';
    if (media) {
        if (index!=0 || linphone_chat_room_get_security_level(room)<LinphoneChatRoomSecurityLevelEncrypted) {
            receipt(ticket,"failed");return;
        }
        m=voice_note(b,room,payload+2);
    } else {
        size_t n=strlen(payload);
        if (!n || n%2 || n>CAP*2) { receipt(ticket,"failed");return; }
        char body[CAP+1];
        for (size_t i=0;i<n;i+=2) {
            int high=nibble(payload[i]),low=nibble(payload[i+1]);
            if (high<0 || low<0 || !(high||low)) { receipt(ticket,"failed");return; }
            body[i/2]=(char)(high*16+low);
        }
        body[n/2]=0;
        m=linphone_chat_room_create_message_from_utf8(room,body);
    }
    if (!m) { receipt(ticket,"failed");return; }
    b->sends[slot]=(Sending){.message=m,.ticket=ticket,.started=now(),.media=media,.previous=-1};
    linphone_chat_message_send(m);
}

static int identity_ok(LinphoneCore *core, LinphoneAddress *identity) {
    const bctbx_list_t *accounts=linphone_core_get_account_list(core);
    LinphoneAccount *account=linphone_core_get_default_account(core);
    if (!accounts || accounts->next || !account) return 0;
    const LinphoneAddress *actual=linphone_account_params_get_identity_address(linphone_account_get_params(account));
    return actual && linphone_address_weak_equal(actual,identity);
}

int main(int argc,char **argv) {
    if (argc==2 && !strcmp(argv[1],"--check")) {
        return linphone_factory_get() ? 0 : 3;
    }
    if (argc!=7 && argc!=8) return 2;
    if (argc==8 && strcmp(argv[7],"--probe") && strcmp(argv[7],"--opener") && strcmp(argv[7],"--room-check") && strcmp(argv[7],"--owner-dm")) return 2;
    /* Credentials arrive in the first hex frame, not argv, the environment, or disk. */
    char conf[32768];
    unsigned conf_n=0;
    for (;;) {
        int h=getchar();
        if (h=='\n') break;
        int l=getchar();
        h=nibble(h);l=nibble(l);
        if(h<0 || l<0 || !(h||l) || conf_n>=sizeof(conf)-1) return 2;
        conf[conf_n++]=(char)(h*16+l);
    }
    if (!conf_n) return 2;
    conf[conf_n]=0;
    LinphoneFactory *factory=linphone_factory_get();
    linphone_factory_set_data_dir(factory,argv[3]);
    linphone_factory_set_cache_dir(factory,argv[3]);
    linphone_factory_set_download_dir(factory,argv[3]);
    LinphoneConfig *cfg=linphone_config_new_from_buffer(conf);
    memset(conf,0,sizeof(conf));
    if (!cfg) return 3;
    LinphoneCore *core=linphone_factory_create_core_with_config_3(factory,cfg,NULL);
    linphone_config_unref(cfg);
    if (!core) return 3;

    Bridge b={0};
    b.private_dir=argv[3];
    if (argc==8 && !strcmp(argv[7],"--owner-dm")) {
        b.owner_dm=1;
    } else if (argc==8) {
        b.probe_mode=1;
        b.room_check=!strcmp(argv[7],"--room-check");
        b.opener=b.room_check||!strcmp(argv[7],"--opener");
        if (!fgets(b.probe,sizeof(b.probe),stdin)) { linphone_core_unref(core); return 2; }
        size_t n=strlen(b.probe);
        if (n<14 || b.probe[n-1]!='\n') { linphone_core_unref(core); return 2; }
        b.probe[n-1]=0;
    }
    LinphoneAddress *local=linphone_factory_create_address(factory,argv[1]);
    b.owner=linphone_factory_create_address(factory,argv[2]);
    if (strcmp(argv[5],"-")) b.group=linphone_factory_create_address(factory,argv[5]);
    if (strcmp(argv[6],"-")) b.other=linphone_factory_create_address(factory,argv[6]);
    int outcome=3;
    LinphoneChatRoom *out_room=NULL;
    LinphoneChatMessage *out_message=NULL;
    int sent_report=0,room_report=-1;
    if (!local || !b.owner || (strcmp(argv[5],"-")&&!b.group) ||
        (strcmp(argv[6],"-")&&!b.other) || (!!b.group != !!b.other) ||
        linphone_address_weak_equal(local,b.owner) || !identity_ok(core,local)) goto finish;
    linphone_core_set_root_ca(core,argv[4]);
    linphone_core_set_file_transfer_server(core,"https://files.linphone.org:443/http-file-transfer-server/hft.php");
    linphone_core_set_network_reachable(core,FALSE);
    linphone_core_enable_video_capture(core,FALSE);
    linphone_core_enable_video_display(core,FALSE);
    linphone_core_set_use_files(core,TRUE);
    linphone_core_enable_lime_x3dh(core,TRUE);
    linphone_core_set_message_sending_delay(core,3);
    linphone_core_set_user_data(core,&b);
    LinphoneCoreCbs *callbacks=linphone_factory_create_core_cbs(factory);
    linphone_core_cbs_set_message_received(callbacks,receive);
    linphone_core_add_callbacks(core,callbacks);
    linphone_core_cbs_unref(callbacks);
    if (linphone_core_start(core)) goto finish;
    linphone_core_enter_foreground(core);
    linphone_core_set_file_transfer_server(core,"https://files.linphone.org:443/http-file-transfer-server/hft.php");
    int flags=fcntl(STDIN_FILENO,F_GETFL);
    if (flags<0 || fcntl(STDIN_FILENO,F_SETFL,flags|O_NONBLOCK)<0) goto stop;
    linphone_core_set_network_reachable(core,TRUE);
    LinphoneAccount *account=linphone_core_get_default_account(core);
    struct timespec delay={0,20000000};
    char line[FRAME];
    size_t cursor=0;
    int over=0,previous=-1;
    for (;;) {
        linphone_core_iterate(core);
        check_sends(&b);
        int state=(int)linphone_account_get_state(account);
        if (state!=previous) {
            previous=state;
            if (state==LinphoneRegistrationOk && !b.owner_dm) { puts("BCM_READY"); fflush(stdout); }
            else if (state==LinphoneRegistrationFailed) break;
            else { puts("BCM_WAIT"); fflush(stdout); }
        }
        if ((b.opener||b.owner_dm) && state==LinphoneRegistrationOk && !out_room) {
            out_room=start_room(core,&b);
            if (!out_room) { puts("BCM_ROOM_UNAVAILABLE"); fflush(stdout); break; }
        }
        if (out_room && b.owner_dm) {
            if (linphone_chat_room_get_state(out_room)==LinphoneChatRoomStateCreationFailed) break;
            if (state==LinphoneRegistrationOk && linphone_chat_room_get_state(out_room)==LinphoneChatRoomStateCreated
                && direct_room(out_room,&b) &&
                linphone_chat_room_get_security_level(out_room)>=LinphoneChatRoomSecurityLevelEncrypted) {
                if (!b.dm) { b.dm=out_room; puts("BCM_READY"); fflush(stdout); }
            } else if (b.dm) {
                b.dm=NULL; puts("BCM_WAIT"); fflush(stdout);
            }
        } else if (out_room && !out_message) {
            LinphoneChatRoomState rs=linphone_chat_room_get_state(out_room);
            if (b.room_check && room_report!=(int)rs) {
                printf("BCM_ROOM state=%d security=%d direct=%d\n",(int)rs,
                       (int)linphone_chat_room_get_security_level(out_room),direct_room(out_room,&b));
                fflush(stdout);
                room_report=(int)rs;
            }
            if (rs==LinphoneChatRoomStateCreationFailed || rs==LinphoneChatRoomStateTerminated) break;
            if (rs==LinphoneChatRoomStateCreated && direct_room(out_room,&b) &&
                linphone_chat_room_get_security_level(out_room)>=LinphoneChatRoomSecurityLevelEncrypted) {
                if (b.room_check) { outcome=0; break; }
                char intro[256];
                snprintf(intro,sizeof(intro),"Hey Khalil, Sonia here. I figured I'd make the first move. Reply with %s and I'll know Linphone works both ways.",b.probe);
                out_message=linphone_chat_room_create_message_from_utf8(out_room,intro);
                if (!out_message) break;
                linphone_chat_message_send(out_message);
                puts("BCM_OPENER_SUBMITTED"); fflush(stdout);
            }
        } else if (out_message && !sent_report) {
            LinphoneChatMessageState ms=linphone_chat_message_get_state(out_message);
            if (ms==LinphoneChatMessageStateDelivered || ms==LinphoneChatMessageStateDeliveredToUser ||
                ms==LinphoneChatMessageStateDisplayed) {
                puts("BCM_OPENER_SERVER_ACK"); fflush(stdout); sent_report=1;
            } else if (ms==LinphoneChatMessageStateNotDelivered) {
                puts("BCM_OPENER_FAILED"); fflush(stdout); sent_report=1;
            }
        }
        /* fgets/getchar hold buffered config bytes; the parent writes only the
           config until BCM_READY. Unbuffered reads are used from here on. */
        char buf[1024];
        ssize_t n=read(STDIN_FILENO,buf,sizeof(buf));
        if (!n) { outcome=0; break; }
        if (n<0 && errno!=EAGAIN && errno!=EWOULDBLOCK && errno!=EINTR) break;
        for(ssize_t j=0;j<n;++j) {
            if (buf[j]=='\n') {
                if (!over && !b.probe_mode) { line[cursor]=0; respond(&b,line); }
                cursor=0;over=0;
            } else if (cursor<sizeof(line)-1) {
                line[cursor++]=buf[j]; if(!buf[j]) over=1;
            } else over=1;
        }
        nanosleep(&delay,NULL);
    }
stop:
    linphone_core_stop(core);
finish:
    for(int i=0;i<OUT;i++) if (b.sends[i].message) linphone_chat_message_unref(b.sends[i].message);
    if (out_message) linphone_chat_message_unref(out_message);
    if (out_room) linphone_chat_room_unref(out_room);
    for (int i=0;i<2;i++) if (b.rooms[i]) linphone_chat_room_unref(b.rooms[i]);
    if (local) linphone_address_unref(local);
    if (b.owner) linphone_address_unref(b.owner);
    if (b.group) linphone_address_unref(b.group);
    if (b.other) linphone_address_unref(b.other);
    linphone_core_unref(core);
    return outcome;
}
