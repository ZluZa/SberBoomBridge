// Included in the pinned Shairport Sync build. Only the parent has access to
// this socket. No network listener and no device identifiers from the browser.
#include <stdint.h>
#include "remote/remote.h"

extern ssize_t ap2_event_send_simple_modern_media_remote_command(rtsp_conn_info *, unsigned int);

static void bridge_remote_loop(void) {
  int type = 0;
  socklen_t len = sizeof(type);
  if (getsockopt(STDIN_FILENO, SOL_SOCKET, SO_TYPE, &type, &len) || type != SOCK_DGRAM)
    return;
  for (;;) {
    uint32_t req[3];
    ssize_t n = recv(STDIN_FILENO, req, sizeof(req), 0);
    if (n < 0 && errno == EINTR) continue;
    if (n != sizeof(req)) return;
    uint32_t reply[2] = {req[0], 0};
    pthread_rwlock_rdlock(&principal_conn_lock);
    rtsp_conn_info *c = principal_conn;
    if (c && c->airplay_type == ap_2 && c->event_channel_fd > 0 && c->airplay_gid) {
      uint32_t session = (uint32_t)c->connection_number + 1;
      if (req[1] == 99) {
        reply[1] = session;
      } else if (session == req[2] && (req[1] == rcsc_play_pause ||
                 req[1] == rcsc_next_item || req[1] == rcsc_previous_item)) {
        if (ap2_event_send_simple_modern_media_remote_command(c, req[1]) > 0)
          reply[1] = session;
      }
    }
    pthread_rwlock_unlock(&principal_conn_lock);
    if (send(STDIN_FILENO, reply, sizeof(reply), 0) != sizeof(reply)) return;
  }
}
