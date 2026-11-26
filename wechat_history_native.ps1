# Read the exposed controls of one WeChat history window. No clipboard or input.
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$req = [Console]::In.ReadToEnd() | ConvertFrom-Json
$handle = [IntPtr]([long]$req.hwnd)
$element = [Windows.Automation.AutomationElement]::FromHandle($handle)
function Assert-Owner {
    $c = $element.Current
    if ($c.NativeWindowHandle -ne $req.hwnd -or $c.Name -cne $req.title -or
        $c.ProcessId -ne $req.pid -or (Get-Process -Id $c.ProcessId).ProcessName -ine 'Weixin') {
        throw 'Window changed'
    }
}
function Rect($elem) {
    $b = $elem.Current.BoundingRectangle
    if ($b.IsEmpty) { throw 'Missing bounds' }
    return @($b.X, $b.Y, $b.Width, $b.Height)
}
function OfType($parent, $scope, $type) {
    $cond = New-Object Windows.Automation.PropertyCondition([Windows.Automation.AutomationElement]::ControlTypeProperty, $type)
    return $parent.FindAll($scope, $cond)
}
Assert-Owner
$type = [Windows.Automation.ControlType]
$tabs = @(OfType $element 'Descendants' $type::Tab | Where-Object { $_.Current.Name -ceq '消息类型' })
$lists = @(OfType $element 'Descendants' $type::List | Where-Object {
    $_.Current.Name -ceq '聊天记录' -and $_.Current.ClassName -ceq 'mmui::RecyclerListView' -and
    $_.Current.AutomationId -ceq 'chat_log_message_list' })
$edits = @(OfType $element 'Descendants' $type::Edit | Where-Object {
    $_.Current.Name -ceq '搜索' -and $_.Current.ClassName -ceq 'mmui::XValidatorTextEdit' })
if ($tabs.Count -ne 1 -or $edits.Count -ne 1 -or $lists.Count -ne 1) { throw 'Unrecognized history controls' }
$editValue = $null
if (-not $edits[0].TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern, [ref]$editValue)) {
    throw 'No search value'
}
$tabItems = @(foreach ($button in (OfType $tabs[0] 'Descendants' $type::TabItem)) {
    $c = $button.Current
    if ($c.ProcessId -ne $req.pid -or $c.IsOffscreen) { throw 'Unrecognized filter' }
    @{name=$c.Name; rect=(Rect $button); id=$c.AutomationId}
})
$list = $lists[0]
$rows = @(foreach ($item in (OfType $list 'Children' $type::ListItem)) {
    $c = $item.Current
    if ($c.ProcessId -ne $req.pid -or $c.IsOffscreen) { continue }
    @{kind=$c.ClassName; label=$c.Name; rect=(Rect $item)}
})
Assert-Owner
@{bounds=(Rect $element); list=(Rect $list); empty=($editValue.Current.Value -ceq '');
  tabs=$tabItems; rows=$rows} | ConvertTo-Json -Depth 5 -Compress
