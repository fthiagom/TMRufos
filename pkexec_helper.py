#!/usr/bin/env python3
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time


def emit(event: str, **kwargs):
    payload = {"event": event, **kwargs}
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def run_cmd(cmd, check=True, capture=True):
    emit("log", msg=f"$ {' '.join(cmd)}")
    res = subprocess.run(cmd, check=False, capture_output=capture, text=True)
    if check and res.returncode != 0:
        err = (res.stderr or res.stdout or "").strip()
        raise RuntimeError(f"Falha ao executar {' '.join(cmd)}: {err}")
    return res


def part_path(dev_path: str, num: int) -> str:
    return f"{dev_path}p{num}" if dev_path[-1].isdigit() else f"{dev_path}{num}"


def unmount_device(dev_path: str):
    emit("log", msg=f"Desmontando partições de {dev_path}...")
    res = subprocess.run(
        ["lsblk", "-ln", "-o", "PATH", dev_path],
        capture_output=True, text=True,
    )
    paths = [
        p.strip() for p in res.stdout.splitlines()
        if p.strip() and p.strip() != dev_path
    ]
    for p in paths:
        subprocess.run(["umount", "-f", p], capture_output=True)


def clear_bitlocker_metadata(dev_path: str):
    emit("log", msg=f"Verificando assinaturas BitLocker em {dev_path}...")
    parts_res = subprocess.run(
        ["lsblk", "-ln", "-o", "PATH", dev_path],
        capture_output=True, text=True,
    )
    targets = [dev_path] + [
        p.strip() for p in parts_res.stdout.splitlines()
        if p.strip() and p.strip() != dev_path
    ]

    found_bitlocker = False
    for t in targets:
        info = subprocess.run(["blkid", t], capture_output=True, text=True).stdout
        if "BitLocker" in info or "BITLK" in info:
            found_bitlocker = True
            emit("log", msg=f"BitLocker detectado em {t}. Limpando assinaturas...")
            subprocess.run(["wipefs", "-a", t], capture_output=True)

    emit("log", msg=f"Zerando headers iniciais e finais de {dev_path}...")
    run_cmd(["dd", "if=/dev/zero", f"of={dev_path}", "bs=1M", "count=2", "conv=fsync"], check=False)

    size_res = subprocess.run(["blockdev", "--getsize64", dev_path], capture_output=True, text=True)
    if size_res.returncode == 0 and size_res.stdout.strip().isdigit():
        total_bytes = int(size_res.stdout.strip())
        seek_mb = max(0, (total_bytes // (1024 * 1024)) - 2)
        if seek_mb > 0:
            run_cmd(
                ["dd", "if=/dev/zero", f"of={dev_path}", "bs=1M", "count=2", f"seek={seek_mb}", "conv=fsync"],
                check=False,
            )

    if not found_bitlocker:
        emit("log", msg="Nenhuma assinatura BitLocker explícita encontrada; limpeza preventiva concluída.")


def inspect_isohybrid(iso_path: str, apply_fix: bool = False):
    """Verifica assinatura MBR híbrida na ISO e aplica isohybrid se solicitado."""
    is_mbr_hybrid = False
    try:
        with open(iso_path, "rb") as f:
            mbr = f.read(512)
            if len(mbr) == 512 and mbr[510:512] == b"\x55\xaa":
                is_mbr_hybrid = True
    except Exception as e:
        emit("log", msg=f"Aviso ao inspecionar cabeçalho ISO: {e}")
        return

    if is_mbr_hybrid:
        emit("log", msg="ISO híbrida detectada (assinatura MBR 0x55AA presente — compatível com Legacy/UEFI).")
        return

    emit("log", msg="ISO não possui cabeçalho híbrido MBR.")
    if apply_fix:
        if shutil.which("isohybrid"):
            emit("log", msg="Aplicando isohybrid --uefi na ISO...")
            res = run_cmd(["isohybrid", "--uefi", iso_path], check=False)
            if res.returncode != 0:
                emit("log", msg="Tentando isohybrid padrão (sem --uefi)...")
                run_cmd(["isohybrid", iso_path], check=False)
        else:
            emit("log", msg="Aviso: utilitário 'isohybrid' não encontrado (instale syslinux-utils).")


def format_partition(part: str, fs_type: str, label: str, cluster_bytes: int = 0):
    fs = fs_type.upper()
    if fs == "FAT32":
        cmd = ["mkfs.vfat", "-F", "32", "-n", label[:11]]
        if cluster_bytes >= 512:
            spc = max(1, min(128, cluster_bytes // 512))
            cmd.extend(["-s", str(spc)])
        cmd.append(part)
        run_cmd(cmd)
    elif fs == "NTFS":
        cmd = ["mkfs.ntfs", "-Q", "-L", label[:32]]
        if cluster_bytes >= 512:
            cmd.extend(["-c", str(cluster_bytes)])
        cmd.append(part)
        run_cmd(cmd)
    elif fs == "EXFAT":
        cmd = ["mkfs.exfat", "-L", label[:15]]
        if cluster_bytes >= 512:
            cmd.extend(["-c", str(cluster_bytes)])
        cmd.append(part)
        run_cmd(cmd)
    elif fs == "EXT4":
        cmd = ["mkfs.ext4", "-F", "-L", label[:16]]
        if cluster_bytes in (1024, 2048, 4096):
            cmd.extend(["-b", str(cluster_bytes)])
        elif cluster_bytes > 4096:
            emit("log", msg="EXT4 suporta bloco máximo de 4096 bytes; ajustando para 4096.")
            cmd.extend(["-b", "4096"])
        cmd.append(part)
        run_cmd(cmd)
    else:
        raise ValueError(f"Sistema de arquivos não suportado: {fs_type}")


def wipe_and_partition(
    dev_path: str,
    scheme: str,
    fs_type: str,
    label: str,
    persistence_mb: int = 0,
    disable_bitlocker: bool = False,
    cluster_bytes: int = 0,
):
    unmount_device(dev_path)
    if disable_bitlocker:
        clear_bitlocker_metadata(dev_path)

    emit("log", msg=f"Limpando tabela de partições de {dev_path}...")
    run_cmd(["wipefs", "-a", dev_path], check=False)

    table = "gpt" if scheme.upper() == "GPT" else "msdos"
    run_cmd(["parted", "-s", dev_path, "mklabel", table])

    if persistence_mb > 0:
        res = run_cmd(["blockdev", "--getsize64", dev_path])
        total_mb = int(res.stdout.strip()) // (1024 * 1024)
        split_mb = max(2048, total_mb - persistence_mb)
        part1_type = "primary" if table == "msdos" else "BOOT"
        part2_type = "primary" if table == "msdos" else "PERSIST"
        run_cmd(["parted", "-s", dev_path, "mkpart", part1_type, "1MiB", f"{split_mb}MiB"])
        run_cmd(["parted", "-s", dev_path, "mkpart", part2_type, f"{split_mb}MiB", "100%"])
        run_cmd(["parted", "-s", dev_path, "set", "1", "boot", "on"])
    else:
        part1_type = "primary" if table == "msdos" else "BOOT"
        run_cmd(["parted", "-s", dev_path, "mkpart", part1_type, "1MiB", "100%"])
        run_cmd(["parted", "-s", dev_path, "set", "1", "boot", "on"])

    run_cmd(["partprobe", dev_path], check=False)
    time.sleep(1.5)

    p1 = part_path(dev_path, 1)
    p2 = part_path(dev_path, 2)

    format_partition(p1, fs_type, label, cluster_bytes=cluster_bytes)

    if persistence_mb > 0 and os.path.exists(p2):
        emit("log", msg=f"Formatando partição de persistência ({persistence_mb} MB)...")
        run_cmd(["mkfs.ext4", "-F", "-L", "casper-rw", p2])
        with tempfile.TemporaryDirectory() as tmp_p2:
            run_cmd(["mount", p2, tmp_p2])
            try:
                with open(os.path.join(tmp_p2, "persistence.conf"), "w", encoding="utf-8") as f:
                    f.write("/ union\n")
            finally:
                subprocess.run(["umount", tmp_p2], capture_output=True)

    return p1, (p2 if persistence_mb > 0 else None)


def burn_dd(
    iso_path: str,
    dev_path: str,
    disable_bitlocker: bool = False,
    ensure_hybrid: bool = False,
):
    inspect_isohybrid(iso_path, apply_fix=ensure_hybrid)
    unmount_device(dev_path)
    if disable_bitlocker:
        clear_bitlocker_metadata(dev_path)

    total = os.path.getsize(iso_path)
    chunk_size = 4 * 1024 * 1024
    written = 0
    start = time.time()

    emit("log", msg=f"Gravando em modo DD: {iso_path} -> {dev_path}")
    with open(iso_path, "rb") as src, open(dev_path, "wb", buffering=0) as dst:
        while True:
            buf = src.read(chunk_size)
            if not buf:
                break
            dst.write(buf)
            written += len(buf)
            elapsed = max(0.001, time.time() - start)
            speed = (written / (1024 * 1024)) / elapsed
            emit("progress", done=written, total=total, speed_mbs=round(speed, 2))

    emit("log", msg="Sincronizando buffers (fsync)...")
    os.sync()
    emit("done", msg="Gravação DD concluída com sucesso!")


def write_win11_autounattend(
    target_dir: str,
    bypass_tpm: bool,
    bypass_account: bool,
    disable_bitlocker: bool,
):
    if not (bypass_tpm or bypass_account or disable_bitlocker):
        return

    emit("log", msg="Aplicando autounattend.xml (Windows 11)...")
    cmds = []
    if bypass_tpm:
        cmds.extend([
            r'reg.exe add "HKLM\SYSTEM\Setup\LabConfig" /v BypassTPMCheck /t REG_DWORD /d 1 /f',
            r'reg.exe add "HKLM\SYSTEM\Setup\LabConfig" /v BypassSecureBootCheck /t REG_DWORD /d 1 /f',
            r'reg.exe add "HKLM\SYSTEM\Setup\LabConfig" /v BypassRAMCheck /t REG_DWORD /d 1 /f',
            r'reg.exe add "HKLM\SYSTEM\Setup\LabConfig" /v BypassStorageCheck /t REG_DWORD /d 1 /f',
            r'reg.exe add "HKLM\SYSTEM\Setup\LabConfig" /v BypassCPUCheck /t REG_DWORD /d 1 /f',
        ])
    if bypass_account:
        cmds.append(
            r'reg.exe add "HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\OOBE" /v BypassNRO /t REG_DWORD /d 1 /f'
        )
    if disable_bitlocker:
        cmds.append(
            r'reg.exe add "HKLM\SYSTEM\CurrentControlSet\Control\BitLocker" /v PreventDeviceEncryption /t REG_DWORD /d 1 /f'
        )

    run_sync_xml = "\n".join(
        f"""        <RunSynchronousCommand wcm:action="add">
          <Order>{i + 1}</Order>
          <Path>{c}</Path>
        </RunSynchronousCommand>"""
        for i, c in enumerate(cmds)
    )

    xml_content = f"""<?xml version="1.0" encoding="utf-8"?>
<unattend xmlns="urn:schemas-microsoft-com:unattend" xmlns:wcm="http://schemas.microsoft.com/WMIConfig/2002/State">
  <settings pass="windowsPE">
    <component name="Microsoft-Windows-Setup" processorArchitecture="amd64" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS">
      <RunSynchronous>
{run_sync_xml}
      </RunSynchronous>
    </component>
  </settings>
</unattend>
"""
    with open(os.path.join(target_dir, "autounattend.xml"), "w", encoding="utf-8") as f:
        f.write(xml_content)


def copy_iso_tree(src_dir: str, dst_dir: str, split_wim: bool = False):
    total_bytes = 0
    files_to_copy = []
    for root, _, files in os.walk(src_dir):
        for fn in files:
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, src_dir)
            size = os.path.getsize(full)
            total_bytes += size
            files_to_copy.append((full, rel, size))

    done = 0
    start = time.time()
    for full, rel, size in files_to_copy:
        out_path = os.path.join(dst_dir, rel)
        os.makedirs(os.path.dirname(out_path), exist_ok=True)

        if (
            split_wim
            and rel.lower() == os.path.join("sources", "install.wim")
            and size > 4 * 1024 * 1024 * 1024
        ):
            emit("log", msg="install.wim > 4GB detectado. Dividindo com wimlib-imagex split...")
            swm_path = os.path.join(os.path.dirname(out_path), "install.swm")
            run_cmd(["wimlib-imagex", "split", full, swm_path, "3800"])
            done += size
        else:
            with open(full, "rb") as s, open(out_path, "wb") as d:
                while True:
                    buf = s.read(4 * 1024 * 1024)
                    if not buf:
                        break
                    d.write(buf)
                    done += len(buf)
                    elapsed = max(0.001, time.time() - start)
                    speed = (done / (1024 * 1024)) / elapsed
                    emit("progress", done=done, total=max(1, total_bytes), speed_mbs=round(speed, 2))


def burn_iso_mode(
    iso_path: str,
    dev_path: str,
    scheme: str,
    fs_type: str,
    label: str,
    is_windows: bool,
    bypass_tpm: bool,
    bypass_account: bool,
    persistence_mb: int,
    disable_bitlocker: bool = False,
    cluster_bytes: int = 0,
    ensure_hybrid: bool = False,
):
    if not is_windows:
        inspect_isohybrid(iso_path, apply_fix=ensure_hybrid)

    p1, _ = wipe_and_partition(
        dev_path, scheme, fs_type, label,
        persistence_mb=persistence_mb,
        disable_bitlocker=disable_bitlocker,
        cluster_bytes=cluster_bytes,
    )

    with tempfile.TemporaryDirectory() as iso_mnt, tempfile.TemporaryDirectory() as usb_mnt:
        run_cmd(["mount", "-o", "loop,ro", iso_path, iso_mnt])
        try:
            run_cmd(["mount", p1, usb_mnt])
            try:
                split_wim = is_windows and fs_type.upper() == "FAT32"
                copy_iso_tree(iso_mnt, usb_mnt, split_wim=split_wim)
                if is_windows:
                    write_win11_autounattend(usb_mnt, bypass_tpm, bypass_account, disable_bitlocker)
                elif scheme.upper() == "MBR":
                    if os.path.exists(os.path.join(usb_mnt, "isolinux", "isolinux.cfg")):
                        emit("log", msg="Instalando bootloader Syslinux...")
                        run_cmd(["syslinux", "-i", p1], check=False)
                emit("log", msg="Sincronizando dados (fsync)...")
                os.sync()
            finally:
                subprocess.run(["umount", usb_mnt], capture_output=True)
        finally:
            subprocess.run(["umount", iso_mnt], capture_output=True)

    emit("done", msg="Pendrive bootável criado com sucesso!")


def burn_wintogo(
    iso_path: str,
    dev_path: str,
    wim_index: int = 1,
    label: str = "WIN_TO_GO",
    disable_bitlocker: bool = True,
    cluster_bytes: int = 0,
):
    """Cria estrutura Windows To Go (GPT: ESP FAT32 + NTFS com wimlib-imagex apply)."""
    unmount_device(dev_path)
    if disable_bitlocker:
        clear_bitlocker_metadata(dev_path)

    emit("log", msg=f"Preparando disco GPT para Windows To Go em {dev_path}...")
    run_cmd(["wipefs", "-a", dev_path], check=False)
    run_cmd(["parted", "-s", dev_path, "mklabel", "gpt"])
    run_cmd(["parted", "-s", dev_path, "mkpart", "ESP", "fat32", "1MiB", "261MiB"])
    run_cmd(["parted", "-s", dev_path, "set", "1", "esp", "on"])
    run_cmd(["parted", "-s", dev_path, "mkpart", "WINTOGO", "ntfs", "261MiB", "100%"])
    run_cmd(["partprobe", dev_path], check=False)
    time.sleep(1.5)

    p_esp = part_path(dev_path, 1)
    p_win = part_path(dev_path, 2)

    format_partition(p_esp, "FAT32", "SYSTEM", cluster_bytes=0)
    format_partition(p_win, "NTFS", label, cluster_bytes=cluster_bytes)

    with tempfile.TemporaryDirectory() as iso_mnt, \
         tempfile.TemporaryDirectory() as esp_mnt, \
         tempfile.TemporaryDirectory() as win_mnt:
        run_cmd(["mount", "-o", "loop,ro", iso_path, iso_mnt])
        try:
            wim_path = None
            for candidate in ("sources/install.wim", "sources/install.esd"):
                full = os.path.join(iso_mnt, candidate)
                if os.path.isfile(full):
                    wim_path = full
                    break
            if not wim_path:
                raise FileNotFoundError("install.wim / install.esd não encontrado na ISO do Windows.")

            emit("log", msg=f"Aplicando imagem índice {wim_index} de {os.path.basename(wim_path)} em {p_win}...")
            proc = subprocess.Popen(
                ["wimlib-imagex", "apply", wim_path, str(wim_index), p_win],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            assert proc.stdout is not None
            for line in proc.stdout:
                line = line.strip()
                if line:
                    emit("log", msg=line)
            rc = proc.wait()
            if rc != 0:
                raise RuntimeError(f"wimlib-imagex apply falhou com código {rc}")

            run_cmd(["mount", p_esp, esp_mnt])
            run_cmd(["mount", p_win, win_mnt])
            try:
                efi_src = os.path.join(win_mnt, "Windows", "Boot", "EFI")
                efi_dst = os.path.join(esp_mnt, "EFI", "Microsoft", "Boot")
                fallback_dst = os.path.join(esp_mnt, "EFI", "Boot")
                os.makedirs(efi_dst, exist_ok=True)
                os.makedirs(fallback_dst, exist_ok=True)

                if os.path.isdir(efi_src):
                    for fn in os.listdir(efi_src):
                        s_file = os.path.join(efi_src, fn)
                        if os.path.isfile(s_file):
                            shutil.copy2(s_file, os.path.join(efi_dst, fn))
                    bootmgfw = os.path.join(efi_src, "bootmgfw.efi")
                    if os.path.isfile(bootmgfw):
                        shutil.copy2(bootmgfw, os.path.join(fallback_dst, "bootx64.efi"))
                    emit("log", msg="Arquivos UEFI (bootmgfw.efi / bootx64.efi) copiados para a partição ESP.")

                iso_bcd = os.path.join(iso_mnt, "efi", "microsoft", "boot", "bcd")
                if os.path.isfile(iso_bcd):
                    shutil.copy2(iso_bcd, os.path.join(efi_dst, "BCD"))
                    emit("log", msg="BCD base copiado. Caso o boot peça reparo na 1ª inicialização, rode: bcdboot W:\\Windows /s S: /f UEFI")
                os.sync()
            finally:
                subprocess.run(["umount", win_mnt], capture_output=True)
                subprocess.run(["umount", esp_mnt], capture_output=True)
        finally:
            subprocess.run(["umount", iso_mnt], capture_output=True)

    emit("done", msg="Windows To Go gravado com sucesso!")


def burn_bios_flash(
    dev_path: str,
    bios_file: str,
    rename_to: str = "",
    freedos_img: str = "",
    label: str = "BIOS_FLASH",
    disable_bitlocker: bool = True,
    cluster_bytes: int = 4096,
):
    """Prepara pendrive FAT32 MBR universal para Flash de BIOS (ASUS, Gigabyte, MSI, etc.)."""
    if not bios_file or not os.path.isfile(bios_file):
        raise FileNotFoundError("Arquivo de BIOS (.ROM/.BIN/.CAP/etc.) não encontrado.")

    if freedos_img and os.path.isfile(freedos_img):
        emit("log", msg=f"Gravando base FreeDOS ({os.path.basename(freedos_img)}) antes de copiar a BIOS...")
        unmount_device(dev_path)
        if disable_bitlocker:
            clear_bitlocker_metadata(dev_path)
        run_cmd(["dd", f"if={freedos_img}", f"of={dev_path}", "bs=1M", "conv=fsync"])
        run_cmd(["partprobe", dev_path], check=False)
        time.sleep(1.5)
        p1 = part_path(dev_path, 1)
        if not os.path.exists(p1):
            p1 = dev_path
    else:
        p1, _ = wipe_and_partition(
            dev_path,
            scheme="MBR",
            fs_type="FAT32",
            label=label,
            persistence_mb=0,
            disable_bitlocker=disable_bitlocker,
            cluster_bytes=cluster_bytes,
        )

    target_name = rename_to.strip() if rename_to.strip() else os.path.basename(bios_file)
    with tempfile.TemporaryDirectory() as usb_mnt:
        run_cmd(["mount", p1, usb_mnt])
        try:
            dst = os.path.join(usb_mnt, target_name)
            emit("log", msg=f"Copiando BIOS para raiz do pendrive: {target_name}")
            shutil.copy2(bios_file, dst)
            os.sync()
        finally:
            subprocess.run(["umount", usb_mnt], capture_output=True)

    emit("done", msg=f"Pendrive de BIOS pronto! Arquivo '{target_name}' gravado na raiz (FAT32/MBR).")


def install_ventoy(
    dev_path: str,
    ventoy_tgz: str,
    scheme: str,
    reserve_mb: int = 0,
    disable_bitlocker: bool = False,
):
    if not ventoy_tgz or not os.path.isfile(ventoy_tgz):
        raise FileNotFoundError("Arquivo ventoy-*-linux.tar.gz não encontrado.")

    unmount_device(dev_path)
    if disable_bitlocker:
        clear_bitlocker_metadata(dev_path)

    emit("log", msg="Limpando tabela de partições antes do Ventoy...")
    run_cmd(["wipefs", "-a", dev_path], check=False)

    with tempfile.TemporaryDirectory() as tmp_dir:
        emit("log", msg=f"Extraindo {os.path.basename(ventoy_tgz)}...")
        run_cmd(["tar", "-xzf", ventoy_tgz, "-C", tmp_dir])

        installer = None
        for root, _, files in os.walk(tmp_dir):
            if "Ventoy2Disk.sh" in files:
                installer = os.path.join(root, "Ventoy2Disk.sh")
                break
        if not installer:
            raise RuntimeError("Ventoy2Disk.sh não encontrado dentro do pacote.")

        os.chmod(installer, 0o755)
        cmd = [installer, "-i", "-I"]
        if scheme.upper() == "GPT":
            cmd.append("-g")
        if reserve_mb > 0:
            cmd.extend(["-r", str(reserve_mb)])
        cmd.append(dev_path)

        emit("log", msg=f"Instalando Ventoy em {dev_path}...")
        proc = subprocess.Popen(
            cmd,
            cwd=os.path.dirname(installer),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.strip()
            if line:
                emit("log", msg=line)
        rc = proc.wait()
        if rc != 0:
            raise RuntimeError(f"Ventoy2Disk.sh falhou com código {rc}")

    os.sync()
    emit("done", msg="Ventoy instalado com sucesso! Agora é só copiar as ISOs para a partição Ventoy.")


def run_badblocks(dev_path: str, write_test: bool = False, passes: int = 1):
    unmount_device(dev_path)
    flags = "-wsv" if write_test else "-sv"
    extra_passes = max(0, passes - 1)
    mode_desc = "ESCRITA + LEITURA (destrutivo)" if write_test else "SOMENTE LEITURA"
    emit("log", msg=f"Iniciando badblocks ({mode_desc}, {passes} passe(s)) em {dev_path}...")

    cmd = ["badblocks", flags, "-p", str(extra_passes), dev_path]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert proc.stdout is not None
    for line in proc.stdout:
        line = line.strip()
        if line:
            emit("log", msg=line)
    rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"badblocks retornou código {rc}")
    emit("done", msg="Teste de bad blocks concluído sem erros críticos.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--mode", required=True,
        choices=["dd", "iso", "windows", "wintogo", "ventoy", "bios", "badblocks"],
    )
    parser.add_argument("--dev", required=True)
    parser.add_argument("--iso", default="")
    parser.add_argument("--ventoy-tgz", default="")
    parser.add_argument("--ventoy-reserve-mb", type=int, default=0)
    parser.add_argument("--bios-file", default="")
    parser.add_argument("--bios-rename", default="")
    parser.add_argument("--freedos-img", default="")
    parser.add_argument("--wim-index", type=int, default=1)
    parser.add_argument("--scheme", default="GPT")
    parser.add_argument("--fs", default="FAT32")
    parser.add_argument("--cluster-bytes", type=int, default=0)
    parser.add_argument("--label", default="BOOT_USB")
    parser.add_argument("--persistence-mb", type=int, default=0)
    parser.add_argument("--bypass-tpm", action="store_true")
    parser.add_argument("--bypass-account", action="store_true")
    parser.add_argument("--disable-bitlocker", action="store_true")
    parser.add_argument("--ensure-hybrid", action="store_true")
    parser.add_argument("--badblocks-write", action="store_true")
    parser.add_argument("--badblocks-passes", type=int, default=1)
    args = parser.parse_args()

    try:
        if args.mode == "dd":
            burn_dd(
                args.iso, args.dev,
                disable_bitlocker=args.disable_bitlocker,
                ensure_hybrid=args.ensure_hybrid,
            )
        elif args.mode == "iso":
            burn_iso_mode(
                args.iso, args.dev, args.scheme, args.fs, args.label,
                is_windows=False, bypass_tpm=False, bypass_account=False,
                persistence_mb=args.persistence_mb,
                disable_bitlocker=args.disable_bitlocker,
                cluster_bytes=args.cluster_bytes,
                ensure_hybrid=args.ensure_hybrid,
            )
        elif args.mode == "windows":
            burn_iso_mode(
                args.iso, args.dev, args.scheme, args.fs, args.label,
                is_windows=True, bypass_tpm=args.bypass_tpm,
                bypass_account=args.bypass_account, persistence_mb=0,
                disable_bitlocker=args.disable_bitlocker,
                cluster_bytes=args.cluster_bytes,
            )
        elif args.mode == "wintogo":
            burn_wintogo(
                args.iso, args.dev,
                wim_index=args.wim_index,
                label=args.label,
                disable_bitlocker=args.disable_bitlocker,
                cluster_bytes=args.cluster_bytes,
            )
        elif args.mode == "ventoy":
            install_ventoy(
                args.dev, args.ventoy_tgz, args.scheme,
                reserve_mb=args.ventoy_reserve_mb,
                disable_bitlocker=args.disable_bitlocker,
            )
        elif args.mode == "bios":
            burn_bios_flash(
                args.dev, args.bios_file,
                rename_to=args.bios_rename,
                freedos_img=args.freedos_img,
                label=args.label or "BIOS_FLASH",
                disable_bitlocker=args.disable_bitlocker,
                cluster_bytes=args.cluster_bytes or 4096,
            )
        elif args.mode == "badblocks":
            run_badblocks(
                args.dev,
                write_test=args.badblocks_write,
                passes=args.badblocks_passes,
            )
    except Exception as e:
        emit("error", msg=str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()