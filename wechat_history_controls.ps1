# Work only within the main WeChat window selected by the Python navigator.
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$ae = [Windows.Automation.AutomationElement]
$type = [Windows.Automation.ControlType]
$scope = [Windows.Automation.TreeScope]::Descendants

function Find-LocalResult($rows, $chat, $ownerProcess) {
    $localSection = $false
    foreach ($row in $rows) {
        $props = $row.Current
        if (!$props.AutomationId) {
            $localSection = $props.Name -cin @('联系人','群聊','最常使用')
        } elseif ($localSection -and $props.ClassName -ceq 'mmui::SearchContentCellView' -and
                  $props.AutomationId -ceq ('search_item_' + $chat) -and $props.Name -ceq $chat -and
                  $props.IsEnabled -and $props.ProcessId -eq $ownerProcess) { $row }
    }
}

function Find-Controls($parent, $property, $value, $kind) {
    $condition = [Windows.Automation.AndCondition]::new(
        [Windows.Automation.PropertyCondition]::new($property, $value),
        [Windows.Automation.PropertyCondition]::new($ae::ControlTypeProperty, $kind))
    $parent.FindAll($scope, $condition) | Where-Object {
        $_.Current.ProcessId -eq $root.Current.ProcessId -and $_.Current.IsEnabled -and !$_.Current.IsOffscreen
    }
}

function Locate-Control($element, $state) {
    $rect = $element.Current.BoundingRectangle
    if ($rect.IsEmpty -or $rect.Width -le 1 -or $rect.Height -le 1) { return @{state='unavailable'} }
    $target = $root
    if ($state -eq 'contact') {
        $walker = [Windows.Automation.TreeWalker]::RawViewWalker
        $p = $element
        while ($p -and $p.Current.NativeWindowHandle -eq 0) { $p = $walker.GetParent($p) }
        if (!$p -or $p.Current.ClassName -cne 'mmui::SearchContentPopover' -or
            $p.Current.ProcessId -ne $root.Current.ProcessId) { return @{state='unavailable'} }
        $target = $p
    }
    $window = $target.Current.BoundingRectangle
    return @{state=$state; rect=@($rect.Left,$rect.Top,$rect.Width,$rect.Height);
             target=$target.Current.NativeWindowHandle;
             window=@($window.Left,$window.Top,$window.Width,$window.Height)}
}

function Get-NextControl {
    if ($root.Current.Name -cne '微信' -or $root.Current.ProcessId -ne $request.pid -or
        (Get-Process -Id $root.Current.ProcessId).ProcessName -ine 'Weixin') { return @{state='changed'} }
    $chat = [string]$request.chat
    $header = 'content_view.top_content_view.title_h_view'
    $titleId = "$header.left_v_view.left_content_v_view.left_ui_.big_title_line_h_view.current_chat_name_label"
    $titles = @(Find-Controls $root $ae::AutomationIdProperty $titleId $type::Text)
    $searches = @(Find-Controls $root $ae::NameProperty '搜索' $type::Edit)
    $lists = @(Find-Controls $root $ae::AutomationIdProperty 'search_list' $type::List)
    if ($request.stage -eq 'clear') {
        if ($lists.Count -eq 1 -and $searches.Count -eq 1) {
            $value = $searches[0].GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern)
            if ($value.Current.Value -ceq $chat) { $value.SetValue('') }
        }
        return @{state='done'}
    }
    if ($titles.Count -eq 1 -and $titles[0].Current.Name -ceq $chat -and !$lists.Count) {
        $toolbars = @(Find-Controls $root $ae::AutomationIdProperty (
            "$header.right_v_view.right_content_h_view.right_content_v_view.right_ui_") $type::Group)
        if ($toolbars.Count -eq 1) {
            $buttons = @(Find-Controls $toolbars[0] $ae::NameProperty '聊天记录' $type::Button)
            if ($buttons.Count -eq 1) {
                if ($request.stage -eq 'invoke_history') {
                    $pattern = $null
                    if (!$buttons[0].TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern, [ref]$pattern)) {
                        return @{state='invoke_unsupported'}
                    }
                    $pattern.Invoke()
                    return @{state='invoked'}
                }
                return Locate-Control $buttons[0] 'history'
            }
        }
        return @{state='unavailable'}
    }
    # Invoking a button must never start or change a search.
    if ($request.stage -cin @('selected','invoke_history')) { return @{state='not_selected'} }
    if (!$lists.Count) {
        $sessions = @(Find-Controls $root $ae::AutomationIdProperty 'session_list' $type::List)
        if ($sessions.Count -eq 1) {
            $items = @(Find-Controls $sessions[0] $ae::AutomationIdProperty ('session_item_' + $chat) $type::ListItem)
            if ($items.Count -eq 1) { return Locate-Control $items[0] 'session' }
        }
    }
    if ($searches.Count -ne 1) { return @{state='unavailable'} }
    $editor = $searches[0]
    $value = $editor.GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern)
    if ($value.Current.IsReadOnly) { return @{state='unavailable'} }
    if ($value.Current.Value -cne $chat) {
        if ($value.Current.Value -ne '') { return @{state='search_in_use'} }
        if ($request.stage -ne 'open') { return @{state='changed'} }
        $editor.SetFocus()
        $value.SetValue($chat)
        $script:enteredQuery = $true
    }
    for ($attempt=0; $attempt -lt 11; $attempt++) {
        $lists = @(Find-Controls $root $ae::AutomationIdProperty 'search_list' $type::List)
        if ($lists.Count -eq 1 -and $value.Current.Value -ceq $chat) {
            $rows = $lists[0].FindAll($scope, [Windows.Automation.PropertyCondition]::new($ae::ControlTypeProperty,$type::ListItem))
            $hits = @(Find-LocalResult $rows $chat $root.Current.ProcessId)
            if ($hits.Count -eq 1 -and !$hits[0].Current.IsOffscreen) { return Locate-Control $hits[0] 'contact' }
            if ($hits.Count -gt 1) { return @{state='ambiguous'} }
        }
        Start-Sleep -Milliseconds 90
    }
    return @{state='no_result'}
}

# Dot sourcing exposes the row classifier to the standalone PowerShell tests.
if ($MyInvocation.InvocationName -eq '.') { return }
$request = [Console]::In.ReadToEnd() | ConvertFrom-Json
$root = $ae::FromHandle([IntPtr][long]$request.hwnd)
$script:enteredQuery = $false
try { $result = Get-NextControl } catch {
    $result = @{state='unavailable'; reason=('uia_' + $_.Exception.GetBaseException().GetType().Name)}
}
$result['entered'] = $script:enteredQuery
[Console]::WriteLine((ConvertTo-Json -InputObject $result -Compress))
