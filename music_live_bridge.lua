-- @description TwelveTake - MIDI Bridge
-- Run from REAPER Actions. The upstream file provides the MIDI editing handlers.
-- Extend the upstream batch dispatcher with guarded note and CC operations.
local scripts = reaper.GetResourcePath() .. "/Scripts/"
dofile(scripts .. "reaper_mcp_bridge.lua")
if not DSL_FUNCTIONS then return end  -- upstream declined to start a second copy

local known_projects = {}
local function project_identity()
    local active, path = reaper.EnumProjects(-1, "")
    if path and path ~= "" then
        known_projects[active] = nil
        return path
    end
    -- The project pointer is stable for an open tab. A new run of this action
    -- gets a fresh map, and no IDs or other state are written into the project.
    local open = {}
    local i = 0
    while true do
        local project = reaper.EnumProjects(i, "")
        if not project then break end
        open[project] = true
        i = i + 1
    end
    for project in pairs(known_projects) do
        if not open[project] then known_projects[project] = nil end
    end
    if not known_projects[active] then
        known_projects[active] = "reaper-unsaved:" .. reaper.genGuid()
    end
    return known_projects[active]
end

local function target(track_index, item_index, expected_project, expected_state)
    local project = reaper.EnumProjects(-1, "")
    local path = project_identity()
    local track = reaper.GetTrack(project, track_index)
    local item = track and reaper.GetTrackMediaItem(track, item_index)
    local take = item and reaper.GetActiveTake(item)
    if not take or not reaper.TakeIsMIDI(take) then
        return {ok=false, error="No active MIDI take at this track and item"}
    end
    local _, item_guid = reaper.GetSetMediaItemInfo_String(item, "GUID", "", false)
    local _, take_guid = reaper.GetSetMediaItemTakeInfo_String(take, "GUID", "", false)
    local valid, hash = reaper.MIDI_GetHash(take, false, "")
    if not valid then return {ok=false, error="Could not read the MIDI revision"} end
    local position = reaper.GetMediaItemInfo_Value(item, "D_POSITION")
    local length = reaper.GetMediaItemInfo_Value(item, "D_LENGTH")
    local _, note_count = reaper.MIDI_CountEvts(take)
    local state = table.concat({reaper.GetTrackGUID(track), item_guid, take_guid, hash,
        string.format("%.17g", position), string.format("%.17g", length),
        string.format("%.17g", reaper.GetMediaItemTakeInfo_Value(take, "D_PLAYRATE")),
        string.format("%.17g", reaper.GetMediaItemTakeInfo_Value(take, "D_STARTOFFS")),
        string.format("%.17g", reaper.MIDI_GetPPQPosFromProjTime(take, position)),
        string.format("%.17g", reaper.MIDI_GetPPQPosFromProjQN(take, 1) - reaper.MIDI_GetPPQPosFromProjQN(take, 0))}, "|")
    if expected_project and (expected_project ~= path or expected_state ~= state) then
        return {ok=false, error="Project, take or MIDI notes changed. Inspect the item again."}
    end
    return {ok=true, project=path, state=state, note_count=note_count, take_name=reaper.GetTakeName(take)}
end

DSL_FUNCTIONS.FuukoMidiTarget = target
DSL_FUNCTIONS.FuukoMidiBridge = function() return {ok=true, adapter=1} end
DSL_FUNCTIONS.FuukoProjectIdentity = function() return {ok=true,project=project_identity()} end

local cc_shapes = {[0]="step", [1]="linear", [2]="slow", [3]="fast_start", [4]="fast_end", [5]="bezier"}

local function cc_context(track_index, item_index)
    local item = reaper.GetTrackMediaItem(reaper.GetTrack(0,track_index),item_index)
    local origin = reaper.GetMediaItemInfo_Value(item,"D_POSITION")
    return reaper.GetActiveTake(item), reaper.TimeMap2_timeToQN(0,origin), item
end

local function cc_point(take, origin, i, tick, channel, controller, value)
    local ok, shape = reaper.MIDI_GetCCShape(take,i)
    return {index=i, beat=reaper.MIDI_GetProjQNFromPPQPos(take,tick)-origin,
        channel=channel, controller=controller, value=value, shape=ok and cc_shapes[shape] or "unknown"}
end

DSL_FUNCTIONS.FuukoReadCC = function(track_index,item_index,controller,channel,offset,limit)
    local take, origin = cc_context(track_index,item_index)
    local _, _, count = reaper.MIDI_CountEvts(take)
    local points, total = {}, 0
    for i=0,count-1 do
        local ok,_,_,tick,msg,ch,control,value = reaper.MIDI_GetCC(take,i)
        if ok and msg==0xb0 and ch==channel and control==controller then
            if total>=offset and total-offset<limit then
                points[#points+1] = cc_point(take,origin,i,tick,ch,control,value)
            end
            total = total + 1
        end
    end
    return {ok=true, points=points, total=total}
end

local function find_cc(take,tick,channel,controller)
    local _, _, count = reaper.MIDI_CountEvts(take)
    local found, old_value
    for i=0,count-1 do
        local ok,_,_,pos,msg,ch,control,value = reaper.MIDI_GetCC(take,i)
        if ok and pos==tick and msg==0xb0 and ch==channel and control==controller then
            if found then return nil,nil,"Several CC points already exist at this tick" end
            found, old_value = i,value
        end
    end
    return found,old_value
end

DSL_FUNCTIONS.FuukoSetCC = function(track_index,item_index,values)
    local take, origin, item = cc_context(track_index,item_index)
    local tick = math.floor(reaper.MIDI_GetPPQPosFromProjQN(take,origin+values.beat)+0.5)
    local position = reaper.GetMediaItemInfo_Value(item,"D_POSITION")
    local length = reaper.GetMediaItemInfo_Value(item,"D_LENGTH")
    local first = math.floor(reaper.MIDI_GetPPQPosFromProjTime(take,position)+0.5)
    local last = math.floor(reaper.MIDI_GetPPQPosFromProjTime(take,position+length)+0.5)
    if tick<first or tick>last then return {ok=false,error="CC beat is outside the MIDI item"} end
    local i, old, error_message = find_cc(take,tick,values.channel,values.controller)
    if error_message then return {ok=false,error=error_message} end
    if i then
        if old~=values.value and not reaper.MIDI_SetCC(take,i,nil,nil,nil,nil,nil,nil,values.value,true) then
            return {ok=false,error="REAPER rejected the CC update"}
        end
    else
        if not reaper.MIDI_InsertCC(take,false,false,tick,0xb0,values.channel,values.controller,values.value) then
            return {ok=false,error="REAPER rejected the CC insertion"}
        end
        reaper.MIDI_Sort(take)
        i, old, error_message = find_cc(take,tick,values.channel,values.controller)
        if not i then return {ok=false,error=error_message or "Read the item again to locate the CC point"} end
        -- Continuous expression/modulation interpolates, while pedals switch at their own tick.
        local shape = (values.controller==1 or values.controller==11) and 1 or 0
        if not reaper.MIDI_SetCCShape(take,i,shape,0,true) then
            return {ok=false,error="CC inserted but REAPER rejected its shape; read the item again"}
        end
        old = nil
    end
    local ok,_,_,ppq,_,channel,controller,value = reaper.MIDI_GetCC(take,i)
    if not ok then return {ok=false,error="Read the item again to locate the CC point"} end
    return {ok=true, point=cc_point(take,origin,i,ppq,channel,controller,value), changed_count=old==value and 0 or 1}
end

DSL_FUNCTIONS.FuukoSetMidiNote = function(track_index, item_index, values)
    local track = reaper.GetTrack(0,track_index)
    local item = reaper.GetTrackMediaItem(track,item_index)
    local take = reaper.GetActiveTake(item)
    local ok, selected, muted, start_tick, end_tick, channel, pitch, velocity =
        reaper.MIDI_GetNote(take,values.note_index)
    if not ok then return {ok=false,error="Note index no longer exists"} end
    local pos = reaper.GetMediaItemInfo_Value(item,"D_POSITION")
    local first_qn = reaper.TimeMap2_timeToQN(0,pos)
    local function to_tick(beat)
        return math.floor(reaper.MIDI_GetPPQPosFromProjQN(take,first_qn + beat) + 0.5)
    end
    local first = values.start_beat and to_tick(values.start_beat) or start_tick
    local last = values.end_beat and to_tick(values.end_beat) or end_tick
    if first >= last then return {ok=false,error="The note must end after its start at the take's PPQ resolution"} end
    pitch = values.pitch or pitch
    velocity = values.velocity or velocity
    local _, count = reaper.MIDI_CountEvts(take)
    -- REAPER pairs note offs by channel/pitch. Ambiguous pairs can change another note.
    if values.pitch or values.start_beat or values.end_beat then
        for i=0,count-1 do
            if i ~= values.note_index then
                local valid,_,_,a,b,ch,p = reaper.MIDI_GetNote(take,i)
                if valid and ch == channel and p == pitch and a < last and first < b then
                    return {ok=false,error="This edit overlaps another note of the same pitch and channel"}
                end
            end
        end
    end
    if not reaper.MIDI_SetNote(take,values.note_index,nil,nil,first,last,nil,pitch,velocity,true) then
        return {ok=false,error="REAPER rejected the note edit"}
    end
    reaper.MIDI_Sort(take)
    for i=0,count-1 do
        local valid,sel,mut,a,b,ch,p,v = reaper.MIDI_GetNote(take,i)
        if valid and sel == selected and mut == muted and a == first and b == last and
            ch == channel and p == pitch and v == velocity then return {ok=true,note_index=i} end
    end
    return {ok=false,error="Edit applied; read the MIDI item again to locate the note"}
end
