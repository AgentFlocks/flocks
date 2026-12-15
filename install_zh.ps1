# Flocks 中国用户安装脚本
# 用法: powershell -c "irm https://gitee.com/flocks/flocks/raw/main/install_zh.ps1 | iex"
#       powershell -c "& ([scriptblock]::Create((irm https://gitee.com/flocks/flocks/raw/main/install_zh.ps1))) -Version main -InstallTui"

param(
    [switch]$InstallTui,
    [string]$Version = $env:VERSION,
    [switch]$Help
)

$ErrorActionPreference = "Stop"

$RepoSlug = if ([string]::IsNullOrWhiteSpace($env:FLOCKS_REPO_SLUG)) { "flocks/flocks" } else { $env:FLOCKS_REPO_SLUG }
$DefaultBranch = if ([string]::IsNullOrWhiteSpace($env:FLOCKS_DEFAULT_BRANCH)) { "main" } else { $env:FLOCKS_DEFAULT_BRANCH }
$RawInstallZhShUrl = if ([string]::IsNullOrWhiteSpace($env:FLOCKS_RAW_INSTALL_ZH_SH_URL)) { "https://gitee.com/flocks/flocks/raw/main/install_zh.sh" } else { $env:FLOCKS_RAW_INSTALL_ZH_SH_URL }
$RawInstallZhPs1Url = if ([string]::IsNullOrWhiteSpace($env:FLOCKS_RAW_INSTALL_ZH_PS1_URL)) { "https://gitee.com/flocks/flocks/raw/main/install_zh.ps1" } else { $env:FLOCKS_RAW_INSTALL_ZH_PS1_URL }

function Test-IsWindowsPlatform {
    return [System.Environment]::OSVersion.Platform -eq [System.PlatformID]::Win32NT
}

function Test-IsSystem32Path {
    param([string]$Path)

    if ([string]::IsNullOrWhiteSpace($Path)) {
        return $false
    }

    $rawComparablePath = $Path.TrimEnd('\', '/').Replace('/', '\')

    try {
        $normalizedPath = [System.IO.Path]::GetFullPath($Path)
    }
    catch {
        $normalizedPath = $Path
    }
    $comparablePath = $normalizedPath.TrimEnd('\', '/').Replace('/', '\')

    if ($rawComparablePath -match '^[A-Za-z]:\\Windows\\System32$' -or $comparablePath -match '^[A-Za-z]:\\Windows\\System32$') {
        return $true
    }

    $windowsDir = [Environment]::GetFolderPath("Windows")
    if ([string]::IsNullOrWhiteSpace($windowsDir) -and -not [string]::IsNullOrWhiteSpace($env:SystemRoot)) {
        $windowsDir = $env:SystemRoot
    }

    if ([string]::IsNullOrWhiteSpace($windowsDir)) {
        return $false
    }

    $system32Path = [System.IO.Path]::Combine($windowsDir, "System32").TrimEnd('\', '/').Replace('/', '\')
    return [string]::Equals(
        $comparablePath,
        $system32Path,
        [System.StringComparison]::OrdinalIgnoreCase
    )
}

function Get-DefaultInstallDir {
    param(
        [string]$CurrentDirectory = (Get-Location).Path,
        [string]$HomeDirectory = $HOME
    )

    $baseDirectory = $CurrentDirectory
    if (Test-IsSystem32Path -Path $CurrentDirectory -and -not [string]::IsNullOrWhiteSpace($HomeDirectory)) {
        $baseDirectory = $HomeDirectory
    }

    return ([System.IO.Path]::Combine($baseDirectory, "flocks"))
}

$DefaultInstallDir = Get-DefaultInstallDir
$InstallDir = if ([string]::IsNullOrWhiteSpace($env:FLOCKS_INSTALL_DIR)) { $DefaultInstallDir } else { $env:FLOCKS_INSTALL_DIR }

function Test-IsAdministrator {
    if (-not (Test-IsWindowsPlatform)) {
        return $true
    }

    try {
        $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
        $principal = New-Object Security.Principal.WindowsPrincipal($identity)
        return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    }
    catch {
        return $false
    }
}

function Assert-Administrator {
    if (Test-IsAdministrator) {
        return
    }

    Fail "安装需要管理员权限。请使用“以管理员身份运行”重新打开 PowerShell 后再执行。"
}

function Write-Info {
    param([string]$Message)
    Write-Host "[flocks-bootstrap-zh] $Message"
}

function Fail {
    param([string]$Message)
    Write-Host "[flocks-bootstrap-zh] 错误: $Message" -ForegroundColor Red
    exit 1
}

if ([string]::IsNullOrWhiteSpace($Version)) {
    $Version = $DefaultBranch
}

function Show-Usage {
    Write-Host "用法: install_zh.ps1 [-InstallTui] [-Version <标签或分支>] [-Help]"
    Write-Host ""
    Write-Host "Flocks 中国用户一键安装脚本。"
    Write-Host "该脚本会从 Gitee 下载仓库源码压缩包到临时目录，复制到持久化安装目录后，转交 scripts/install_zh.ps1。"
    Write-Host "默认会在当前目录下创建 'flocks' 子目录。"
    Write-Host "如果当前目录是 Windows System32，则会自动回退到用户主目录。"
    Write-Host "请在“以管理员身份运行”的 PowerShell 窗口中执行此安装脚本。"
    Write-Host "默认会为 scripts/install_zh.ps1 注入国内软件源与 uv 安装镜像。"
    Write-Host "  uv 备用源: https://uv.agentsmirror.com/install-cn.ps1"
    Write-Host "  uv 官方回退: https://astral.sh/uv/install.ps1"
    Write-Host ""
    Write-Host "远程使用："
    Write-Host "  curl -fsSL $RawInstallZhShUrl | bash"
    Write-Host '  powershell -c "irm ' + $RawInstallZhPs1Url + ' | iex"'
    Write-Host '  powershell -c "& ([scriptblock]::Create((irm ' + $RawInstallZhPs1Url + '))) -Version main -InstallTui"'
    Write-Host ""
    Write-Host "选项："
    Write-Host "  -InstallTui          同时安装 TUI 依赖。"
    Write-Host "  -Version <value>     指定标签或分支。默认值: $DefaultBranch"
    Write-Host "  -Help                显示帮助信息。"
    Write-Host ""
    Write-Host "环境变量："
    Write-Host "  VERSION                等同于 -Version。"
    Write-Host "  FLOCKS_INSTALL_DIR     指定持久化安装目录。默认值: $InstallDir"
    Write-Host "  FLOCKS_REPO_SLUG       指定 Gitee 仓库，例如 owner/repo。"
    Write-Host "  FLOCKS_DEFAULT_BRANCH  指定默认分支。默认值: $DefaultBranch"
}

function New-TemporaryDirectory {
    $basePath = [System.IO.Path]::GetTempPath()
    $name = [System.IO.Path]::GetRandomFileName()
    $path = Join-Path $basePath $name
    New-Item -ItemType Directory -Path $path -Force | Out-Null
    return $path
}

function Unblock-InstallFiles {
    param([string]$TargetDir)

    if ([string]::IsNullOrWhiteSpace($TargetDir) -or -not (Test-Path $TargetDir)) {
        return
    }

    try {
        Get-ChildItem -Path $TargetDir -Recurse -File -ErrorAction SilentlyContinue | Unblock-File -ErrorAction SilentlyContinue
    }
    catch {
    }
}

function Remove-ExistingInstallDirectory {
    param([string]$TargetDir)

    if ([string]::IsNullOrWhiteSpace($TargetDir) -or -not (Test-Path -LiteralPath $TargetDir)) {
        return
    }

    Write-Info "正在删除历史 Flocks 安装目录: $TargetDir"
    try {
        Remove-Item -LiteralPath $TargetDir -Recurse -Force -ErrorAction Stop
    }
    catch {
        Fail "无法删除历史 Flocks 安装目录 '$TargetDir'。请关闭正在运行的 Flocks 进程后重试。错误: $($_.Exception.Message)"
    }
}

function Invoke-WorkspaceInstaller {
    param(
        [string]$InstallerPath,
        [string[]]$InstallerArgs = @()
    )

    if ([string]::IsNullOrWhiteSpace($InstallerPath)) {
        Fail "安装脚本路径为空。"
    }

    & powershell -NoProfile -ExecutionPolicy Bypass -File $InstallerPath @InstallerArgs
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
}

function Get-ArchiveCandidateUrls {
    return @(
        "https://gitee.com/$RepoSlug/repository/archive/$Version.zip",
        "https://gitee.com/$RepoSlug/archive/refs/tags/$Version.zip"
    )
}

function Download-Archive {
    param([string]$ArchivePath)

    $lastErrorMessage = $null

    foreach ($url in Get-ArchiveCandidateUrls) {
        Write-Info "尝试下载源码压缩包: $url"
        try {
            $headers = @{
                "User-Agent" = "curl/8.0.0"
            }
            Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $ArchivePath -Headers $headers
            return $url
        }
        catch {
            $lastErrorMessage = $_.Exception.Message
        }
    }

    Fail "无法从 Gitee 下载版本 '$Version' 的源码压缩包。最后错误: $lastErrorMessage"
}

function Resolve-ProjectRoot {
    param([string]$TempDir)

    $candidate = Get-ChildItem -Path $TempDir -Directory | Where-Object {
        Test-Path (Join-Path $_.FullName "scripts\install_zh.ps1")
    } | Select-Object -First 1

    if ($candidate) {
        return $candidate.FullName
    }

    return $null
}

function Set-CnInstallerEnvironment {
    if ([string]::IsNullOrWhiteSpace($env:FLOCKS_INSTALL_LANGUAGE)) {
        $env:FLOCKS_INSTALL_LANGUAGE = "zh-CN"
    }
    if ([string]::IsNullOrWhiteSpace($env:FLOCKS_UV_DEFAULT_INDEX)) {
        $env:FLOCKS_UV_DEFAULT_INDEX = "https://mirrors.aliyun.com/pypi/simple"
    }
    if ([string]::IsNullOrWhiteSpace($env:FLOCKS_UV_INSTALL_SH_URL)) {
        $env:FLOCKS_UV_INSTALL_SH_URL = "https://astral.org.cn/uv/install.sh"
    }
    if ([string]::IsNullOrWhiteSpace($env:FLOCKS_UV_INSTALL_SH_FALLBACK_URL)) {
        $env:FLOCKS_UV_INSTALL_SH_FALLBACK_URL = "https://uv.agentsmirror.com/install-cn.sh"
    }
    if ([string]::IsNullOrWhiteSpace($env:FLOCKS_UV_INSTALL_SH_SECONDARY_FALLBACK_URL)) {
        $env:FLOCKS_UV_INSTALL_SH_SECONDARY_FALLBACK_URL = "https://astral.sh/uv/install.sh"
    }
    if ([string]::IsNullOrWhiteSpace($env:FLOCKS_UV_INSTALL_PS1_URL)) {
        $env:FLOCKS_UV_INSTALL_PS1_URL = "https://astral.org.cn/uv/install.ps1"
    }
    if ([string]::IsNullOrWhiteSpace($env:FLOCKS_UV_INSTALL_PS1_FALLBACK_URL)) {
        $env:FLOCKS_UV_INSTALL_PS1_FALLBACK_URL = "https://uv.agentsmirror.com/install-cn.ps1"
    }
    if ([string]::IsNullOrWhiteSpace($env:FLOCKS_UV_INSTALL_PS1_SECONDARY_FALLBACK_URL)) {
        $env:FLOCKS_UV_INSTALL_PS1_SECONDARY_FALLBACK_URL = "https://astral.sh/uv/install.ps1"
    }
    if ([string]::IsNullOrWhiteSpace($env:FLOCKS_NPM_REGISTRY)) {
        $env:FLOCKS_NPM_REGISTRY = "https://registry.npmmirror.com/"
    }
    if ([string]::IsNullOrWhiteSpace($env:FLOCKS_NODEJS_MANUAL_DOWNLOAD_URL)) {
        $env:FLOCKS_NODEJS_MANUAL_DOWNLOAD_URL = "https://nodejs.org/zh-cn/download"
    }
    if ([string]::IsNullOrWhiteSpace($env:PUPPETEER_CHROME_DOWNLOAD_BASE_URL)) {
        $env:PUPPETEER_CHROME_DOWNLOAD_BASE_URL = "https://cdn.npmmirror.com/binaries/chrome-for-testing"
    }
}

function Main {
    if ($Help) {
        Show-Usage
        return
    }

    Assert-Administrator

    $tempDir = New-TemporaryDirectory
    $archivePath = Join-Path $tempDir "flocks.zip"

    try {
        Write-Info "仓库: $RepoSlug"
        Write-Info "版本: $Version"
        Write-Info "临时目录: $tempDir"
        if ([string]::IsNullOrWhiteSpace($env:FLOCKS_INSTALL_DIR) -and (Test-IsSystem32Path -Path (Get-Location).Path)) {
            Write-Info "当前目录是 Windows System32，安装目录将自动回退到用户主目录。"
        }

        $downloadUrl = Download-Archive -ArchivePath $archivePath

        Write-Info "正在解压源码压缩包..."
        Expand-Archive -Path $archivePath -DestinationPath $tempDir -Force

        $projectRoot = Resolve-ProjectRoot -TempDir $tempDir
        if ([string]::IsNullOrWhiteSpace($projectRoot)) {
            Fail "压缩包已解压，但未找到 scripts\install_zh.ps1。"
        }

        Set-CnInstallerEnvironment
        # 动安装目录之前先问一遍能不能装；没有这一问的旧版本照旧安装。
        $preflight = Join-Path $projectRoot "scripts\install.ps1"
        if (Select-String -LiteralPath $preflight -SimpleMatch '[switch]$Preflight' -Quiet) {
            Invoke-WorkspaceInstaller -InstallerPath $preflight -InstallerArgs @("-Preflight")
        }

        $installParent = Split-Path -Parent $InstallDir
        if ((-not [string]::IsNullOrWhiteSpace($installParent)) -and -not (Test-Path -LiteralPath $installParent)) {
            New-Item -ItemType Directory -Path $installParent -Force | Out-Null
        }
        Remove-ExistingInstallDirectory -TargetDir $InstallDir
        Copy-Item -Path $projectRoot -Destination $InstallDir -Recurse -Force
        Unblock-InstallFiles -TargetDir $InstallDir

        $installerPath = Join-Path $InstallDir "scripts\install_zh.ps1"
        Write-Info "下载来源: $downloadUrl"
        Write-Info "安装目录: $InstallDir"
        Write-Info "开始执行: $installerPath"

        $installerArgs = @()
        if ($InstallTui) {
            $installerArgs += "-InstallTui"
        }

        Invoke-WorkspaceInstaller -InstallerPath $installerPath -InstallerArgs $installerArgs
    }
    finally {
        if (-not [string]::IsNullOrWhiteSpace($tempDir) -and (Test-Path $tempDir)) {
            Remove-Item -Path $tempDir -Recurse -Force
        }
    }
}

Main
