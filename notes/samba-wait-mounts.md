# Make Samba wait for USB disks

If shares live on USB mounts, `smbd` should not start until those paths exist. Drop-in `/etc/systemd/system/smbd.service.d/wait-shares.conf`:

    [Service]
    RequiresMountsFor=/mnt/media /mnt/bulk

Reload systemd and restart `smbd`. If `nmbd` is running and `smbd` is not, a required mount dropped — remount, then start `smbd`.
