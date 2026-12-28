#!/usr/bin/env bash
set -e
sudo apt-get update
sudo apt-get install -y \
  python3-tk \
  python3-pil \
  python3-pil.imagetk \
  parted \
  dosfstools \
  ntfs-3g \
  exfatprogs \
  e2fsprogs \
  wimtools \
  p7zip-full \
  syslinux \
  syslinux-utils \
  util-linux \
  policykit-1