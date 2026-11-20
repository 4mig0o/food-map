[CmdletBinding()]
param()

Add-Type -AssemblyName System.Windows.Forms -ErrorAction SilentlyContinue
Add-Type -AssemblyName System.Drawing -ErrorAction SilentlyContinue

$currentCookie = [Environment]::GetEnvironmentVariable('BILIBILI_COOKIE', 'User')
if ([string]::IsNullOrWhiteSpace($currentCookie)) {
    $currentCookie = [Environment]::GetEnvironmentVariable('BILIBILI_COOKIE', 'Process')
}

function Show-GuiDialog {
    $form = New-Object System.Windows.Forms.Form
    $form.Text = '设置 B站更新 Cookie - 美食地图'
    $form.Size = New-Object System.Drawing.Size(600, 420)
    $form.StartPosition = 'CenterScreen'
    $form.FormBorderStyle = 'FixedDialog'
    $form.MaximizeBox = $false
    $form.MinimizeBox = $false
    $form.TopMost = $true

    $fontRegular = New-Object System.Drawing.Font('Microsoft YaHei', 9, [System.Drawing.FontStyle]::Regular)
    $fontBold = New-Object System.Drawing.Font('Microsoft YaHei', 10, [System.Drawing.FontStyle]::Bold)
    $form.Font = $fontRegular

    $lblTitle = New-Object System.Windows.Forms.Label
    $lblTitle.Location = New-Object System.Drawing.Point(20, 15)
    $lblTitle.Size = New-Object System.Drawing.Size(540, 25)
    $lblTitle.Font = $fontBold
    $lblTitle.Text = 'B站美食地图 - 自动更新 Cookie 设置'
    $form.Controls.Add($lblTitle)

    $lblDesc = New-Object System.Windows.Forms.Label
    $lblDesc.Location = New-Object System.Drawing.Point(20, 45)
    $lblDesc.Size = New-Object System.Drawing.Size(540, 45)
    $lblDesc.Text = '当在美食地图网页点击「一键更新」时，系统会抓取 B站最新探店视频。由于 B站有防爬限制，建议在此配置已登录账号的 Cookie（包含 SESSDATA 等字段）。'
    $form.Controls.Add($lblDesc)

    $txtCookie = New-Object System.Windows.Forms.TextBox
    $txtCookie.Location = New-Object System.Drawing.Point(20, 100)
    $txtCookie.Size = New-Object System.Drawing.Size(540, 190)
    $txtCookie.Multiline = $true
    $txtCookie.ScrollBars = 'Vertical'
    $txtCookie.WordWrap = $true
    if (-not [string]::IsNullOrWhiteSpace($currentCookie)) {
        $txtCookie.Text = $currentCookie
    }
    $form.Controls.Add($txtCookie)

    $btnSave = New-Object System.Windows.Forms.Button
    $btnSave.Location = New-Object System.Drawing.Point(320, 310)
    $btnSave.Size = New-Object System.Drawing.Size(120, 38)
    $btnSave.Text = '保存 Cookie'
    $btnSave.Add_Click({
        $val = $txtCookie.Text.Trim()
        if ([string]::IsNullOrWhiteSpace($val)) {
            [System.Windows.Forms.MessageBox]::Show('Cookie 不能为空。如果想清除，请点击「清空 Cookie」。', '提示', [System.Windows.Forms.MessageBoxButtons]::OK, [System.Windows.Forms.MessageBoxIcon]::Warning)
            return
        }
        [Environment]::SetEnvironmentVariable('BILIBILI_COOKIE', $val, 'User')
        $msg = 'Cookie 已成功保存到当前用户环境变量 (BILIBILI_COOKIE)！' + [Environment]::NewLine + [Environment]::NewLine + '美食地图运行或点击「一键更新」时将自动读取该凭据。'
        [System.Windows.Forms.MessageBox]::Show($msg, '保存成功', [System.Windows.Forms.MessageBoxButtons]::OK, [System.Windows.Forms.MessageBoxIcon]::Information)
        $form.Close()
    })
    $form.Controls.Add($btnSave)

    $btnClear = New-Object System.Windows.Forms.Button
    $btnClear.Location = New-Object System.Drawing.Point(180, 310)
    $btnClear.Size = New-Object System.Drawing.Size(120, 38)
    $btnClear.Text = '清空 Cookie'
    $btnClear.Add_Click({
        $txtCookie.Text = ''
        [Environment]::SetEnvironmentVariable('BILIBILI_COOKIE', $null, 'User')
        [System.Windows.Forms.MessageBox]::Show('已清空保存的 Cookie。', '提示', [System.Windows.Forms.MessageBoxButtons]::OK, [System.Windows.Forms.MessageBoxIcon]::Information)
    })
    $form.Controls.Add($btnClear)

    $btnClose = New-Object System.Windows.Forms.Button
    $btnClose.Location = New-Object System.Drawing.Point(460, 310)
    $btnClose.Size = New-Object System.Drawing.Size(100, 38)
    $btnClose.Text = '关闭'
    $btnClose.Add_Click({ $form.Close() })
    $form.Controls.Add($btnClose)

    $form.CancelButton = $btnClose

    [void]$form.ShowDialog()
}

try {
    Show-GuiDialog
}
catch {
    Write-Host ''
    Write-Host '================== B站 Cookie 设置 ==================' -ForegroundColor Cyan
    Write-Host 'GUI 窗口初始化未完成，进入控制台模式：'
    Write-Host ''
    $inputCookie = Read-Host '请粘贴 Cookie（完成后按回车，直接回车取消）'
    if (-not [string]::IsNullOrWhiteSpace($inputCookie)) {
        [Environment]::SetEnvironmentVariable('BILIBILI_COOKIE', $inputCookie.Trim(), 'User')
        Write-Host 'Cookie 已成功保存！' -ForegroundColor Green
    } else {
        Write-Host '未输入内容，未修改。' -ForegroundColor Yellow
    }
    Write-Host ''
    Read-Host '按回车键关闭窗口...'
}