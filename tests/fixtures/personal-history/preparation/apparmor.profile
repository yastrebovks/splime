# Qualification required; never certified by this text.
#include <tunables/global>
profile splime-qualification12-v1 flags=(attach_disconnected,mediate_deleted) {
  #include <abstractions/base>
  /opt/splime/python/** mr,
  /opt/splime/python/bin/python3.13 rix,
  /opt/splime/sdk/** mr,
  /inputs/** r,
  /output/** rwk,
  /tmp/** rwk,
  /dev/null rw,
  /dev/urandom r,
  deny network,
  deny capability,
  deny /proc/sys/** w,
  deny /sys/** w,
  deny /run/** rwklx,
  deny /var/run/** rwklx,
}
