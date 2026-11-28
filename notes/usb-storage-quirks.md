# USB disk enclosures that drop under UAS

Some USB–SATA bridges (notably Realtek RTL9201, USB id `0bda:9201`) look fine in `lsusb` then vanish under load when Linux uses UAS. Symptoms: the media mount disappears, Plex 404s files, Samba `nmbd` is up but `smbd` is down because it waits on the mount.

Prefer `usb-storage` for that id. Example cmdline fragment in `/boot/firmware/cmdline.txt` (keep it one line with the rest of the existing cmdline):

    usb-storage.quirks=0bda:9201:u usbcore.quirks=0bda:9201:k

Optional `/etc/modprobe.d/rtl9201-uas.conf`:

    options usb-storage quirks=0bda:9201:u

Reconnect the enclosure and check `dmesg` for `usb-storage` instead of `uas`. Do not `mkfs` or wipe the disk to “fix” a UAS drop.

Replace `0bda:9201` with your `lsusb` id if the bridge is different. Use `nofail` in fstab so a missing USB disk does not stall boot.
