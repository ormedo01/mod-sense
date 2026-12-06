-- HumanitZ_PerfOpt v1.2 - Mod anti-stutter para HumanitZ (UE4SS v4.0.0 / UE 4.27)
-- 100% visual/sombras padrao do jogo.
-- Novidades v1.2 (foco em hordas de zumbis + veiculo):
--   1) Adiciona CVars seguros de paralelismo de Tick/EndOfFrame e otimizacoes PhysX de overlap/cloth
--      (tick.AllowAsyncComponentTicks/Dispatch/Cleanup/ConcurrentTickQueue/DoAsyncEndOfFrameTasks/HiPriSkinnedMeshes,
--       p.AllowCachedOverlaps, p.EnableFastOverlapCheck, p.SkipUpdateOverlapsOptimEnabled, p.ApplyAsyncSleepState,
--       p.ClothPhysics.UseTaskThread) — alivia GameThread quando dezenas de zumbis colidem com o carro.
--   2) Le as propriedades reais do UHZAISubsystem ativo (LOD_PlayerDistSQ_High/Medium/Invalid, intervalos)
--      para permitir ajuste cirurgico de IA na proxima iteracao se necessario.
--   3) Identifica no log qual subnivel descarregou se visLevels cair abaixo de 16/16.

local UEHelpers = require("UEHelpers")

local CONFIG = {
    NAV_MAX_SIMULTANEOUS_JOBS = 2,
    NAV_DIRTY_AREAS_FREQ = 5.0,
    NAV_ACTIVE_TILES_INTERVAL = 1.0,
    PIN_ALL_SUBLEVELS = true,
    PIN_START_DELAY_MS = 12000,         -- aguarda o save terminar de carregar
    PIN_STEP_INTERVAL_MS = 600,         -- pre-aquece 1 tile pendente a cada 600ms
    ENABLE_HITCH_LOGGER = false,        -- versao final sem overhead de log (troque para true para debug)
    HITCH_CHECK_MS = 100,
    HITCH_THRESHOLD_SEC = 0.10,         -- >100ms de atraso real alem do tick de 100ms
}

local State = {
    loop_started = false,
    in_gameplay = false,
    cvars_applied_world = nil,
    world_tuned = nil,
    pin_started_world = nil,
    pin_in_progress = false,
    pin_done = false,
    last_tick_clock = nil,
    hitch_count = 0,
    last_vis_count = -1,
    prev_vis_map = {},
}

local function log(msg)
    print(string.format("[HumanitZ_PerfOpt] %s\n", tostring(msg)))
end

local function safe_call(fn, ...)
    local ok, res = pcall(fn, ...)
    if ok then return res end
    return nil
end

local function get_player_info()
    local pc = safe_call(UEHelpers.GetPlayerController)
    if not pc or not pc:IsValid() then return nil, nil, nil end
    local pawn = safe_call(function() return pc.Pawn end)
    if not pawn or not pawn:IsValid() then return pc, nil, nil end
    local destroying = safe_call(function() return pawn:IsActorBeingDestroyed() end)
    if destroying then return pc, nil, nil end
    local loc = safe_call(function() return pawn:K2_GetActorLocation() end)
    return pc, pawn, loc
end

local RUNTIME_CVARS = {
    "s.ForceGCAfterLevelStreamedOut 0",
    "s.UseBackgroundLevelStreaming 1",
    "s.AsyncLoadingTimeLimit 2.0",
    "s.AsyncLoadingUseFullTimeLimit 0",
    "s.PriorityAsyncLoadingExtraTime 2.0",
    "s.LevelStreamingActorsUpdateTimeLimit 1.5",
    "s.PriorityLevelStreamingActorsUpdateExtraTime 1.5",
    "s.UnregisterComponentsTimeLimit 1.5",
    "s.LevelStreamingComponentsRegistrationGranularity 1",
    "s.LevelStreamingComponentsUnregistrationGranularity 1",
    "gc.AllowParallelGC 1",
    "gc.IncrementalBeginDestroyEnabled 1",
    "gc.MultithreadedDestructionEnabled 1",
    "gc.IncrementalGCTimePerFrame 0.0015",
    "gc.FlushStreamingOnGC 0",
    "a.ParallelAnimEvaluation 1",
    "a.ParallelAnimUpdate 1",
    "a.ParallelAnimInterpolation 1",
    "a.ParallelBlendPhysics 1",
    "a.URO.Enable 1",
    "tick.AllowAsyncComponentTicks 1",
    "tick.AllowAsyncTickDispatch 1",
    "tick.AllowAsyncTickCleanup 1",
    "tick.AllowConcurrentTickQueue 1",
    "tick.DoAsyncEndOfFrameTasks 1",
    "tick.HiPriSkinnedMeshes 1",
    "p.AllowCachedOverlaps 1",
    "p.EnableFastOverlapCheck 1",
    "p.SkipUpdateOverlapsOptimEnabled 1",
    "p.ApplyAsyncSleepState 1",
    "p.ClothPhysics.UseTaskThread 1",
    "FX.AllowAsyncTick 1",
    "FX.BatchAsync 1",
    "FX.EarlyScheduleAsync 1",
    "FX.NiagaraComponentPool.Enable 1",
    "AudioThread.EnableBatchProcessing 1",
    "AudioThread.UseBackgroundThreadPool 1",
    "r.Streaming.AmortizeCPUToGPUCopy 1",
    "r.Streaming.NumStaticComponentsProcessedPerFrame 20",
    "r.Streaming.AllowParallelStreamingRenderAssets 1",
    "r.Streaming.UseBackgroundThreadPool 1",
    "r.Streaming.DefragDynamicBounds 1",
    "n.GNavmeshSynchronousTileGeneration 0",
}

local function apply_runtime_cvars(pc, world, wname)
    if State.cvars_applied_world == wname then return end
    local ksl = safe_call(UEHelpers.GetKismetSystemLibrary)
    if not ksl or not ksl:IsValid() then return end

    local applied = 0
    for _, cmd in ipairs(RUNTIME_CVARS) do
        local ok = pcall(function()
            ksl:ExecuteConsoleCommand(world, cmd, pc)
        end)
        if ok then applied = applied + 1 end
    end
    State.cvars_applied_world = wname
    log(string.format("CVars aplicados (%d/%d) no mundo: %s", applied, #RUNTIME_CVARS, wname))
end

local function count_level_states(world, track_diff)
    if not world or not world:IsValid() then return -1, -1, "" end
    local levels = safe_call(function() return world.StreamingLevels end)
    if not levels then return -1, -1, "" end
    local total = safe_call(function() return levels:GetArrayNum() end) or 0
    local vis = 0
    local changed = {}
    for i = 1, total do
        local lvl = safe_call(function() return levels[i] end)
        if lvl and lvl:IsValid() then
            local is_vis = safe_call(function() return lvl:IsLevelVisible() end) and true or false
            if is_vis then vis = vis + 1 end
            if track_diff then
                local prev = State.prev_vis_map[i]
                if prev ~= nil and prev ~= is_vis then
                    local pkg = safe_call(function() return lvl:GetWorldAssetPackageFName():ToString() end) or ("#" .. i)
                    local short = string.match(pkg, "([^/]+)$") or pkg
                    local dis = safe_call(function() return lvl.bDisableDistanceStreaming end)
                    changed[#changed + 1] = string.format("%s(%s,disDist=%s)", short, is_vis and "+VIS" or "-UNLOAD", tostring(dis))
                end
                State.prev_vis_map[i] = is_vis
            end
        end
    end
    return vis, total, table.concat(changed, ",")
end

local function lock_distance_streaming_flags(world)
    local levels = safe_call(function() return world.StreamingLevels end)
    if not levels then return 0 end
    local total = safe_call(function() return levels:GetArrayNum() end) or 0
    local locked = 0
    for i = 1, total do
        local lvl = safe_call(function() return levels[i] end)
        if lvl and lvl:IsValid() then
            pcall(function() lvl.bShouldBlockOnLoad = false end)
            pcall(function() lvl.bShouldBlockOnUnload = false end)
            pcall(function() lvl.bDisableDistanceStreaming = true end)
            locked = locked + 1
        end
    end
    return locked
end

local function fmt_dist_sq(val)
    if type(val) == "number" and val >= 0 then
        return string.format("%.0f (%.1fm)", val, math.sqrt(val) / 100.0)
    end
    return tostring(val)
end

local function inspect_ai_subsystem()
    local subs = safe_call(FindAllOf, "HZAISubsystem")
    if not subs or #subs == 0 then
        log("HZAISubsystem: nao encontrado")
        return
    end
    for idx, ai_sub in ipairs(subs) do
        if ai_sub and ai_sub:IsValid() then
            local fname = safe_call(function() return ai_sub:GetFullName() end) or ("#" .. idx)
            if not string.find(fname, "Default__", 1, true) then
                local d_high = safe_call(function() return ai_sub.LOD_PlayerDistSQ_High end)
                local d_med = safe_call(function() return ai_sub.LOD_PlayerDistSQ_Medium end)
                local d_inv = safe_call(function() return ai_sub.LOD_PlayerDistSQ_Invalid end)
                local idle_i = safe_call(function() return ai_sub.RandIdleCheckInterval end)
                local vital_i = safe_call(function() return ai_sub.VitalCheckInterval end)
                local weather_i = safe_call(function() return ai_sub.WeatherCheckInterval end)
                log(string.format("HZAISubsystem [%s]: High=%s | Med=%s | Inv=%s | Idle=%s | Vital=%s | Weather=%s",
                    fname, fmt_dist_sq(d_high), fmt_dist_sq(d_med), fmt_dist_sq(d_inv),
                    tostring(idle_i), tostring(vital_i), tostring(weather_i)))
            end
        end
    end
end

local function start_staggered_level_pin(wname)
    if not CONFIG.PIN_ALL_SUBLEVELS or State.pin_started_world == wname then return end
    State.pin_started_world = wname
    State.pin_in_progress = true
    State.pin_done = false

    log(string.format("Agendando pre-aquecimento dos StreamingLevels pendentes em %ds...", CONFIG.PIN_START_DELAY_MS / 1000))
    ExecuteWithDelay(CONFIG.PIN_START_DELAY_MS, function()
        local idx = 1
        local verify_tries = 0
        local stop_loop = false
        LoopAsync(CONFIG.PIN_STEP_INTERVAL_MS, function()
            if stop_loop or State.pin_done then
                return true
            end
            ExecuteInGameThread(function()
                if stop_loop or State.pin_done then return end
                if not State.in_gameplay then
                    stop_loop = true
                    return
                end
                local pc = select(1, get_player_info())
                if not pc or not pc:IsValid() then return end
                local world = safe_call(function() return pc:GetWorld() end)
                if not world or not world:IsValid() then return end
                local levels = safe_call(function() return world.StreamingLevels end)
                if not levels then
                    stop_loop = true
                    return
                end
                local total = safe_call(function() return levels:GetArrayNum() end) or 0

                if idx <= total then
                    local lvl = safe_call(function() return levels[idx] end)
                    if lvl and lvl:IsValid() then
                        local pkg = safe_call(function() return lvl:GetWorldAssetPackageFName():ToString() end) or ("#" .. idx)
                        local short = string.match(pkg, "([^/]+)$") or pkg
                        local was_vis = safe_call(function() return lvl:IsLevelVisible() end)
                        pcall(function() lvl.bShouldBlockOnLoad = false end)
                        pcall(function() lvl.bShouldBlockOnUnload = false end)
                        pcall(function() lvl.bDisableDistanceStreaming = true end)
                        pcall(function() lvl:SetShouldBeLoaded(true) end)
                        pcall(function() lvl:SetShouldBeVisible(true) end)
                        if not was_vis then
                            log(string.format("  Pin [%02d/%02d]: %s (solicitado)", idx, total, short))
                        end
                    end
                    idx = idx + 1
                    return
                end

                verify_tries = verify_tries + 1
                local vis, tot = count_level_states(world, false)
                if vis >= tot or verify_tries >= 30 then
                    State.prev_vis_map = {}
                    count_level_states(world, true)
                    State.last_vis_count = vis
                    State.pin_in_progress = false
                    State.pin_done = true
                    stop_loop = true
                    log(string.format("Pre-aquecimento concluido! visiveis=%d/%d (tentativas=%d)",
                        vis, tot, verify_tries))
                elseif verify_tries == 10 or verify_tries == 20 then
                    for i = 1, tot do
                        local lvl = safe_call(function() return levels[i] end)
                        if lvl and lvl:IsValid() then
                            pcall(function() lvl.bDisableDistanceStreaming = true end)
                            pcall(function() lvl:SetShouldBeLoaded(true) end)
                            pcall(function() lvl:SetShouldBeVisible(true) end)
                        end
                    end
                    log(string.format("  Aguardando tiles: vis=%d/%d (re-reforcado)", vis, tot))
                end
            end)
            return false
        end)
    end)
end

local function tune_world_once(world, wname)
    if State.world_tuned == wname then return end
    State.world_tuned = wname

    local navs = safe_call(FindAllOf, "RecastNavMesh")
    if navs then
        for i, nav in ipairs(navs) do
            if nav and nav:IsValid() then
                local before_jobs = safe_call(function() return nav.MaxSimultaneousTileGenerationJobsCount end)
                pcall(function() nav.MaxSimultaneousTileGenerationJobsCount = CONFIG.NAV_MAX_SIMULTANEOUS_JOBS end)
                local after_jobs = safe_call(function() return nav.MaxSimultaneousTileGenerationJobsCount end)
                log(string.format("RecastNavMesh #%d: MaxJobs %s -> %s", i, tostring(before_jobs), tostring(after_jobs)))
            end
        end
    end

    local navsys = safe_call(function() return world.NavigationSystem end)
    if navsys and navsys:IsValid() then
        pcall(function() navsys.DirtyAreasUpdateFreq = CONFIG.NAV_DIRTY_AREAS_FREQ end)
        pcall(function() navsys.ActiveTilesUpdateInterval = CONFIG.NAV_ACTIVE_TILES_INTERVAL end)
    end

    local locked = lock_distance_streaming_flags(world)
    local vis, tot = count_level_states(world, false)
    State.last_vis_count = vis
    log(string.format("StreamingLevels iniciais: vis=%d/%d | flagsTravadas=%d", vis, tot, locked))

    inspect_ai_subsystem()
    start_staggered_level_pin(wname)
end

local function setup_world_if_ready()
    local pc, pawn = get_player_info()
    if not pc or not pawn then return end
    local world = safe_call(function() return pc:GetWorld() end)
    if not world or not world:IsValid() then return end
    local wname = safe_call(function() return world:GetFullName() end) or "world"
    if string.find(wname, "NewMenu", 1, true) then
        State.in_gameplay = false
        State.pin_done = false
        State.pin_in_progress = false
        return
    end
    State.in_gameplay = true
    apply_runtime_cvars(pc, world, wname)
    tune_world_once(world, wname)
end

local function check_hitch_tick()
    if not State.in_gameplay then
        State.last_tick_clock = nil
        return
    end
    local now = os.clock()
    if State.last_tick_clock then
        local dt = now - State.last_tick_clock
        if dt >= (CONFIG.HITCH_CHECK_MS / 1000.0 + CONFIG.HITCH_THRESHOLD_SEC) then
            State.hitch_count = State.hitch_count + 1
            local pc, _, loc = get_player_info()
            local pos_str = loc and string.format("(%.0f,%.0f,%.0f)", loc.X or 0, loc.Y or 0, loc.Z or 0) or "(?)"
            local vis_str = "?"
            local diff_str = ""
            if pc and pc:IsValid() then
                local w = safe_call(function() return pc:GetWorld() end)
                if w and w:IsValid() then
                    local vis, tot, changed = count_level_states(w, State.pin_done)
                    local dv = (State.last_vis_count >= 0 and vis >= 0) and (vis - State.last_vis_count) or 0
                    State.last_vis_count = vis
                    vis_str = string.format("%d/%d(%+d)", vis, tot, dv)
                    if changed and #changed > 0 then
                        diff_str = " | delta=" .. changed
                    end
                end
            end
            local phase = State.pin_done and "POS_PIN" or (State.pin_in_progress and "PRE_AQUEC" or "LOAD")
            local stall_ms = (dt - CONFIG.HITCH_CHECK_MS / 1000.0) * 1000.0
            log(string.format("HITCH #%d [%s]: stall=%.0fms (dt=%.0fms) | pos=%s | visLevels=%s%s",
                State.hitch_count, phase, stall_ms, dt * 1000.0, pos_str, vis_str, diff_str))
        end
    end
    State.last_tick_clock = now
end

local function ensure_loop_started()
    if State.loop_started then return end
    State.loop_started = true
    log("Player entrou em jogo; HumanitZ_PerfOpt v1.2 ativo")

    if CONFIG.ENABLE_HITCH_LOGGER then
        LoopAsync(CONFIG.HITCH_CHECK_MS, function()
            ExecuteInGameThread(function()
                check_hitch_tick()
            end)
            return false
        end)
    end

    LoopAsync(8000, function()
        ExecuteInGameThread(function()
            setup_world_if_ready()
        end)
        return false
    end)
end

RegisterHook("/Script/Engine.PlayerController:ClientRestart", function(self, NewPawn)
    if State.loop_started then return end
    ExecuteWithDelay(4000, function()
        ExecuteInGameThread(function()
            ensure_loop_started()
            setup_world_if_ready()
        end)
    end)
end)

log("HumanitZ_PerfOpt v1.2 carregado (aguardando entrada no mapa)")
