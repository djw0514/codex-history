# Codex History

在 Windows 上浏览同一份本地 Codex 数据目录里、由不同账号创建的会话。选择一条记录即可预览文字消息，也可以复制恢复命令，或在独立终端中按会话 ID 继续。

## 下载安装包

在 [GitHub Releases](https://github.com/djw0514/codex-history/releases/latest) 选择 Windows x64 文件。安装版 `.msi` 会在桌面和开始菜单添加 **Codex History**，可通过 Windows 设置卸载。免安装版 `.exe` 可直接运行。两个版本均不需要系统 Python。程序未签名，请从本仓库下载，并用 `Get-FileHash` 对照 `SHA256SUMS.txt`。

继续会话需要已安装且已登录的 Codex CLI。下文的 Python 安装和运行步骤仅适用于源码版。

## 从源码运行

需要 Windows、带 Tkinter 和 SQLite 的 Python 3.10 或更高版本。应用只用 Python 标准库。继续会话还需要可从 PATH 找到的 Codex CLI，支持独立的 `codex.exe` 或 Windows 上的标准 npm 安装。

在项目根目录打开 PowerShell，运行下面的命令。

```powershell
python -I -B .
```

如需桌面快捷方式和 `codex-history` 命令，执行安装脚本。加上 `-WhatIf` 可先预览。

```powershell
.\scripts\install.ps1
```

安装脚本把桌面“Codex 全部历史”和命令入口指向当前工作目录中的项目。之后修改代码，关闭旧窗口再打开即可生效。如果移动了仓库，请在新位置重新运行安装脚本。

- 用 `-Python` 指定 Python 解释器，用 `-BinDir` 指定命令安装目录。默认命令目录是 `%APPDATA%\npm`。脚本不会修改 PATH。
- 脚本只更新能识别的旧入口。更新前会将已有启动文件备份到 `%LOCALAPPDATA%\CodexHistory\backups` 下按时间命名的目录。
- 如需取消注册，可移除桌面快捷方式、命令目录中的 `codex-history.cmd` 和 `%LOCALAPPDATA%\CodexHistory\codex-history.lnk`。如需恢复原来的启动入口，把备份的同名文件复制回原位置即可。

## 查看和继续

1. 打开“Codex 全部历史”。默认列出交互会话，也可以选择自动执行、辅助任务或全部记录。账号编号按本地创建顺序生成，不代表当前登录账号。
2. 按 `Ctrl+F` 搜索标题、目录、日期或 ID。勾选“包含正文”后，搜索范围包括用户和助手的文字消息。按 `F5` 刷新，按 `Esc` 重置筛选。
3. 选中记录，检查工作目录，点击“在终端继续”。原项目目录已移动时，可以重新选择路径。归档会话和辅助任务仅供查看。

继续会话会在新控制台中调用 `codex resume --no-daemon -C <目录> <会话 ID>`。如果父进程设置了 `TERM=dumb`，工具只会在新控制台的环境中移除这一项。复制命令手动执行时，请先进入对应的项目目录。

## 数据和隐私

- 从 `CODEX_HOME` 指定的目录读取历史，默认使用 `%USERPROFILE%\.codex`。每次只浏览一个目录。单独存放在其他目录或云端的记录不会出现在这里。
- 以只读模式打开 `state_*.sqlite` 和 `thread_history_*.sqlite` 中版本号最高的数据库。已验证的结构为 `state_5` 和 `thread_history_1`。依赖 Codex 内部表结构，升级后如果字段变化，可能需要适配。
- 浏览器不读取登录凭据，不上传、导出或改写对话。能使用此 Windows 用户配置的人也能看到此目录中的跨账号历史，请在可信设备上使用。
- 继续会话由 Codex CLI 处理。发送新消息前请确认当前账号适合接收旧上下文。能预览本地记录不保证当前账号有权限继续该会话。

## 项目结构与测试

| 文件 | 职责 |
| --- | --- |
| `__main__.py` | 启动窗口或终端子进程 |
| `codex_history/storage.py` | 读取本地索引和消息、搜索正文 |
| `codex_history/ui.py` | Tkinter 窗口、筛选和预览 |
| `codex_history/terminal.py` | 查找 CLI、校验参数、启动新控制台 |
| `scripts/` | Windows 安装脚本和命令入口 |
| `tests/test_history.py` | 临时数据库、界面和启动流程测试 |

在 Windows 桌面环境中，从项目根目录执行测试。测试使用临时生成的模拟数据和隐藏窗口，不打开真实会话。

```powershell
python -B -m unittest discover -s tests -v
```

## 构建 Windows 发行包

使用官方 64 位 CPython 3.12（需包含 Tk 和 msilib），在干净的虚拟环境里运行以下命令。

```powershell
python -m pip install --only-binary=:all: PyInstaller==6.22.3
python -B -m unittest discover -s tests -v
python -B scripts/build_exe.py
python -B scripts/build_msi.py
.\scripts\verify_msi.ps1
```

生成文件在 `dist/`，构建和验证中间文件在 `build/`。验证脚本使用 Windows Installer 的管理解包模式，核对 MSI 中的程序与免安装版是否一致，不向系统注册应用。发布工作流由版本标签触发，标签需与 `scripts/build_exe.py` 中的版本一致，例如 `v1.0.0`。
