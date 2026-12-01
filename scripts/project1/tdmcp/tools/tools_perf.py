"""get_cook_performance tool."""

from constants import READ_ONLY, error_result
from registry import TOOL_REGISTRY

# -- Schema --

GET_COOK_PERFORMANCE = {
    "name": "get_cook_performance",
    "description": "Get cook time performance data for operators. Scans children and returns them sorted by highest cost. cookTime is the CPU time of each operator's LAST cook, gpuCookTime the GPU time; budgetPct is CPU plus GPU as a percent of the frame budget (1000/cookRate ms), to spot ops eating the frame. An operator that has not cooked within max_age_frames is not costing anything now: it is marked stale, carries framesSinceCook and no budgetPct, and sorts after the operators that are cooking. Set include_memory=true for memory stats and cook counts per operator.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "default": "/",
                "description": "COMP to scan, all children included (default: '/', the whole project tree). A non-COMP operator is reported on its own",
            },
            "top_n": {
                "type": "integer",
                "default": 20,
                "description": "Number of top results to return",
            },
            "sort": {
                "type": "string",
                "default": "cook",
                "description": "Sort by: 'cook' (total), 'cpu', 'gpu', 'memory', 'cooks' (cook count)",
            },
            "max_age_frames": {
                "type": "integer",
                "default": 10,
                "description": "An operator whose last cook is older than this many frames is stale: listed after the cooking ones, without budgetPct. 0 treats every operator as current",
            },
            "include_memory": {
                "type": "boolean",
                "default": False,
                "description": "Include cpuMemory, gpuMemory, totalCooks, cookedThisFrame, and COMP aggregate times",
            },
        },
    },
    "annotations": READ_ONLY,
}

# -- Handler --


def handle_get_cook_performance(args: dict, server) -> dict:
    try:
        # Default to the actual root, not a hardcoded "/project1" — that errored
        # on any project with a different name. Matches get_errors' root default.
        path = args.get("path") or root.path
        top_n = int(args.get("top_n", 20))
        sort_key = args.get("sort", "cook")
        include_memory = args.get("include_memory", False)
        # memory/cooks sorts read fields gathered only under include_memory
        if sort_key in ("memory", "cooks"):
            include_memory = True

        target = op(path)
        if not target:
            return error_result(f"Path not found: {path}", code="operator_not_found", path=path)

        max_age = int(args.get("max_age_frames", 10))
        try:
            now_frame = absTime.frame
        except NameError:
            now_frame = None
        entries = []
        rate = project.cookRate or 60   # frame budget = 1000/rate ms
        # Only COMPs have children to scan. A single operator is a natural
        # thing to ask about, so report it on its own rather than raising
        # internal_error from a missing findChildren (#64).
        scope = target.findChildren(maxDepth=10) if target.isCOMP else [target]
        for child in scope:
            cook_time = child.cookTime
            if cook_time <= 0:
                if not include_memory:
                    continue
                # Idle operators can still pin CPU/GPU memory or carry cook
                # history; when memory fields are requested, skip only when
                # every such signal is zero (#39).
                if not (child.cpuMemory or child.gpuMemory or child.totalCooks
                        or (child.isCOMP and (child.childrenCPUMemory()
                                              or child.childrenGPUMemory()))):
                    continue
            gpu = getattr(child, 'gpuCookTime', 0) or 0
            entry = {
                "path": child.path,
                "type": child.OPType,
                "family": child.family,
                "cookTime": round(cook_time, 4),
                "cpuCookTime": round(child.cpuCookTime, 4),
            }
            if gpu > 0:
                entry["gpuCookTime"] = round(gpu, 4)
            # cookTime is the duration of the LAST cook, however long ago. An
            # op that cooked once at creation kept its 277 ms forever and
            # outranked everything actually cooking (TouchDesigner/TDMCP#14).
            last = getattr(child, 'cookAbsFrame', None)
            age = None if (now_frame is None or last is None) else max(0, int(now_frame - last))
            if age is not None:
                entry["framesSinceCook"] = age
            if max_age > 0 and age is not None and age > max_age:
                entry["stale"] = True
            else:
                # % of the frame budget: 100 * ms / (1000/rate) == ms*rate/10.
                # CPU and GPU both spend the frame: a 4096x4096 blur read 0.2%
                # on CPU time alone with 2.5 ms on the GPU.
                entry["budgetPct"] = round((cook_time + gpu) * rate / 10.0, 1)

            if child.isCOMP:
                # children cook-time aggregates are cheap and needed for correct
                # cpu/gpu sorting of COMPs even when include_memory is off
                entry["childrenCPUCookTime"] = round(child.childrenCPUCookTime, 4)
                entry["childrenGPUCookTime"] = round(child.childrenGPUCookTime, 4)
            if include_memory:
                entry["cpuMemory"] = child.cpuMemory
                entry["gpuMemory"] = child.gpuMemory
                entry["totalCooks"] = child.totalCooks
                entry["cookedThisFrame"] = child.cookedThisFrame
                if child.isCOMP:
                    entry["childrenCPUMemory"] = child.childrenCPUMemory()
                    entry["childrenGPUMemory"] = child.childrenGPUMemory()

            entries.append(entry)

        # Time sorts rank what is cooking now; stale entries follow, in the same
        # order among themselves. Memory and cook-count sorts are about what an
        # operator holds or has done, so age does not enter.
        def fresh(e):
            return 0 if e.get("stale") else 1

        if sort_key == "gpu":
            entries.sort(key=lambda e: (fresh(e), e.get("gpuCookTime", 0) + e.get("childrenGPUCookTime", 0)), reverse=True)
        elif sort_key == "cpu":
            entries.sort(key=lambda e: (fresh(e), e["cpuCookTime"] + e.get("childrenCPUCookTime", 0)), reverse=True)
        elif sort_key == "memory":
            entries.sort(key=lambda e: e.get("cpuMemory", 0) + e.get("gpuMemory", 0) + e.get("childrenCPUMemory", 0) + e.get("childrenGPUMemory", 0), reverse=True)
        elif sort_key == "cooks":
            entries.sort(key=lambda e: e.get("totalCooks", 0), reverse=True)
        else:
            entries.sort(key=lambda e: (fresh(e), e["cookTime"] + e.get("gpuCookTime", 0)), reverse=True)

        stale_total = sum(1 for e in entries if e.get("stale"))
        entries = entries[:top_n]
        result = {"path": path, "operators": entries, "count": len(entries), "sort": sort_key}
        if stale_total:
            result["staleCount"] = stale_total
            result["note"] = ("{} operator(s) have not cooked in the last {} frames; their times are "
                              "from an old cook, not a current cost".format(stale_total, max_age))
        return result
    except Exception as e:
        return error_result(str(e), code="internal_error")


# -- Registration --

TOOL_REGISTRY.register(GET_COOK_PERFORMANCE, handle_get_cook_performance)
