## Windows 64 位下载

- **安装版**　下载以 `.msi` 结尾的文件，双击安装。安装后可从桌面或开始菜单打开 **Codex History**。在 Windows 设置的“已安装的应用”中卸载。
- **免安装版**　下载以 `.exe` 结尾的文件，直接运行。
- **校验文件**　`SHA256SUMS.txt` 包含两个程序的 SHA-256 值，可用 PowerShell 的 `Get-FileHash` 核对。

两个版本均自带 Python 运行时，无需单独安装 Python。浏览会话使用当前 Windows 用户的本地 Codex 数据。继续会话需要已安装并登录的 Codex CLI，请在发送新消息前确认登录账号。

程序未使用代码签名证书，Windows 可能显示“未知发布者”。请核对下载来源和校验值。
