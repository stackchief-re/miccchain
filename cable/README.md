# VB-Cable installer (shipped with micchain)

The official VB-Audio Virtual Cable driver package, untouched, so a fresh copy
of micchain can install the cable without visiting a web page:

```
VBCABLE_Driver_Pack43.zip   original archive, exactly as downloaded
VB-Cable/                   the same package unpacked (setup + driver files)
```

## Install

1. **Preferences -> Install VB-Cable...** in micchain - it starts the setup
   program elevated, so Windows shows a UAC prompt. Without the app, run
   `VB-Cable\VBCABLE_Setup_x64.exe` by hand **as administrator**.
2. Reboot. The driver only appears after the reboot (the setup says so itself).
3. In micchain press **Refresh**: `CABLE Input` (playback) and `CABLE Output`
   (capture) are now in the device lists.

`VBCABLE_Setup_x64.exe` is the 64-bit installer; `VBCABLE_Setup.exe` is the
32-bit one and does nothing on 64-bit Windows. The setup can look "not
responding" for a few seconds while the driver is registered - that is normal.

## Integrity

```
VBCABLE_Driver_Pack43.zip
sha256 66fd0a4d9f4896ff41632b7e3d53892c085c4561f53e8ae8d0f0bc10eedd1cdd
```

`tools/check_bundles.py` verifies the shipped archives against the checksums
recorded in `main.py` and this file.

## License

VB-CABLE is donationware by Vincent Burel / VB-Audio (<https://vb-audio.com>,
<https://vb-cable.com>). Its licence (`VB-Cable/readme.txt`) allows the package
to be copied and distributed **as is, without modification**, but not to be
integrated into another software installation without the author's agreement.
This folder therefore carries the unmodified archive and the app only launches
the original setup program: nothing is wrapped, repackaged or installed
silently. If this repository is published, the licence asks for two things -
mention the origin (www.vb-cable.com) and that VB-CABLE is donationware - or
keep the repository private / drop this folder.
