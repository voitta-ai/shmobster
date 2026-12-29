# Sets slack-room's options on Windows, where the Claude desktop app has no form for them. README.md says how to run it.
# Wrapped in a block, so that pasting it into a console does not feed its own lines to the questions.
& {
  $plugin = 'slack-room@voitta'
  $exe = Get-ChildItem "$env:LOCALAPPDATA\Claude-Data" -Directory -ErrorAction SilentlyContinue |
    ForEach-Object { Join-Path $_.FullName 'claude-code' } | Where-Object { Test-Path $_ } |
    ForEach-Object { Get-ChildItem $_ -Recurse -File -Filter 'claude.exe' -ErrorAction SilentlyContinue } |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1 -ExpandProperty FullName
  if (-not $exe -and (Test-Path "$env:USERPROFILE\.local\bin\claude.exe")) { $exe = "$env:USERPROFILE\.local\bin\claude.exe" }
  if (-not $exe) { Write-Host 'STOP: claude.exe was not found. Nothing was saved.'; return }
  Write-Host "Using $exe"
  Write-Host 'Press Enter to leave an option as it is.'

  $values = @{}
  $questions = [ordered]@{
    channel = @('Slack channel ID (C...)', '^C[A-Z0-9]+$')
    owner   = @('Slack user ID of the person who uses this machine (U...)', '^[UW][A-Z0-9]+$')
    people  = @('Other people who can ask for work: user IDs, with commas between', '^[UW][A-Z0-9]+(\s*,\s*[UW][A-Z0-9]+)*$')
    app_people = @('Those of them whose apps, such as Claude, can ask for work in their name: user IDs, with commas between', '^[UW][A-Z0-9]+(\s*,\s*[UW][A-Z0-9]+)*$')
    agents  = @('Agents that can ask for work: bot user IDs, with commas between', '^[UW][A-Z0-9]+(\s*,\s*[UW][A-Z0-9]+)*$')
    card_agent = @('The one of those agents that puts questions on cards, a shmobster agent: its bot user ID', '^[UW][A-Z0-9]+$')
  }
  foreach ($key in $questions.Keys) {
    $answer = "$(Read-Host $questions[$key][0])".Trim()
    if (-not $answer) { continue }
    if ($answer -cnotmatch $questions[$key][1]) { Write-Host "STOP: that is not a valid value for $key. Nothing was saved."; return }
    $values[$key] = $answer
  }
  $secure = Read-Host 'Slack bot token (xoxb-..., not shown as you paste it)' -AsSecureString
  $token = (New-Object System.Net.NetworkCredential('', $secure)).Password.Trim()
  if ($token) {
    if ($token -cnotmatch '^xoxb-[A-Za-z0-9-]+$') { Write-Host 'STOP: that is not a bot token. Nothing was saved.'; return }
    $values['bot_token'] = $token
  }
  if (-not $values.Count) { Write-Host 'Nothing to save.'; return }

  $OutputEncoding = New-Object System.Text.ASCIIEncoding
  $values | ConvertTo-Json -Compress | & $exe plugin configure $plugin --values-stdin
  if ($LASTEXITCODE -ne 0) { Write-Host "STOP: Claude Code did not save the options (exit code $LASTEXITCODE)."; return }
  & $exe plugin configure $plugin
}
