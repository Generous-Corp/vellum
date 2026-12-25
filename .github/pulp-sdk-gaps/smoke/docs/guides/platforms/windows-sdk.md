# Build a plug-in on Windows with the installed SDK

Use this page to make your own plug-in. You do not need a Pulp source checkout.
To build Pulp itself, see the [Windows platform guide](windows.md).

A test runs the commands on this page every night on a clean Windows machine
with the latest release.

## 1. Install the tools

- Windows 10 version 1903 or later, x64
- [Visual Studio 2022](https://visualstudio.microsoft.com/downloads/) or its
  Build Tools, with the **Desktop development with C++** workload
- Git, CMake 3.24 or later, and NSIS if you want to make an installer:

```text
winget install --id Git.Git -e
winget install --id Kitware.CMake -e
winget install --id NSIS.NSIS -e
```

A plug-in with a JavaScript editor (`UI_SCRIPT`) also needs Python 3 at build
time.

Open a new PowerShell window afterwards, so that it finds the new programs.

## 2. Install Pulp

```powershell
Get-Content -Raw "$env:GITHUB_WORKSPACE\.github\pulp-sdk-gaps\smoke\tools\install\install.ps1" | iex
```

This puts `pulp` in `%USERPROFILE%\.pulp\bin` and adds that folder to your
`PATH`. The SDK is downloaded when you make the first plug-in.

## 3. Make and build a plug-in

```powershell
pulp create demo
cd demo
pulp build
```

The built plug-ins are in `build\VST3` and `build\CLAP`.

## 4. Make an installer

The NSIS installer does not add itself to `PATH`. Do it for this window:

```powershell
$env:Path += ";${env:ProgramFiles(x86)}\NSIS"
pulp ship package --version 1.0.0
```

The installer is in `artifacts`. It is not signed. To sign it, see
[Code signing](windows.md#code-signing-authenticode).
