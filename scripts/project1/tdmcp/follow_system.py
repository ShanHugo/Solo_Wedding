"""
Follow System for TouchDesigner MCP Server

Provides visual feedback when the agent builds networks:
- Smooth pan animation to center network editor on target operators
- Color flash highlighting to indicate action types
- Home-on-COMP zoom to fit when entering components

Standalone class — imported and delegated to by MCPServerExt.
All animations are async via TD's run() with delayFrames.
"""


# Tool → color category mapping
_TOOL_CATEGORIES = {
    # Edit (amber)
    'create_operator':       'edit',
    'build_network':         'edit',
    'wiring':                'edit',
    'pulse_parameter':       'edit',
    'edit_custom_parameters':'edit',
    'edit_operator':         'edit',
    'reposition_operators':  'edit',
    'set_parameters':        'edit',
    'set_dat_content':       'edit',
    'annotation':            'edit',
    'save_project':          'edit',
    # Inspect (blue)
    'get_operator_info':     'inspect',
    'get_connections':       'inspect',
    'list_operators':        'inspect',
    'search_operators':      'inspect',
    'get_errors':            'inspect',
    'get_cook_performance':  'inspect',
    'inspect_values':        'inspect',
    'get_parameters':        'inspect',
    'get_dat_content':       'inspect',
    # View (violet)
    'view_operator':         'view',
    # Delete (red)
    'delete_operator':       'delete',
    # Eval (teal)
    'execute_code':          'eval',
}

_HIGHLIGHT_COLORS = {
    'inspect': (0.25, 0.55, 0.9),
    'edit':    (0.95, 0.65, 0.15),
    'view':    (0.7, 0.35, 0.9),
    'delete':  (0.85, 0.2, 0.2),
    'eval':    (0.25, 0.8, 0.6),
}

# Tools that should trigger home-on-COMP instead of follow-to-op
_HOME_TOOLS = {'list_operators', 'search_operators', 'get_errors', 'get_cook_performance'}

# Tools that should never trigger follow
_SKIP_TOOLS = {'project_info', 'get_help'}


def _delay_ref():
    """Time reference for run(delayFrames=...).

    /ui/local/time is TouchDesigner's own UI clock and is independent of
    the root timeline, so it keeps counting while the project is paused,
    which is how TD sits for most of an editing session. /sys is not
    independent: measured on 2025.33230, a paused root froze /sys-referenced
    runs and plain delayMilliSeconds too, while /ui-referenced runs fired.
    None outside TD, where run() is stubbed anyway."""
    try:
        return op('/ui')
    except Exception:
        return None


class FollowSystem:
    """Async visual feedback system for the MCP server."""

    def __init__(self, ownerComp):
        self.ownerComp = ownerComp

        # Follow pan animation state
        self._follow_gen = 0
        self._follow_anim = None

        # Home-on-COMP animation state
        self._home_anim = None

        # Color flash animation state
        self._color_anims = {}  # opPath -> {original, highlight, gen}
        self._color_gen = 0

    def _seconds_to_frames(self, seconds):
        """Convert seconds to frame count based on project cook rate."""
        return max(0, int(seconds * project.cookRate))

    # -----------------------------------------------------------------
    # Public API
    # -----------------------------------------------------------------

    def trigger(self, tool_name, args, result):
        """Main entry — called after each tool call. Dispatches follow + color."""
        if tool_name in _SKIP_TOOLS:
            return

        # Follow pan
        try:
            self._trigger_follow(tool_name, args, result)
        except Exception:
            pass

        # Color flash
        try:
            self._trigger_color_flash(tool_name, args, result)
        except Exception:
            pass

    # -----------------------------------------------------------------
    # Follow Target Resolution
    # -----------------------------------------------------------------

    def _get_follow_target(self, tool_name, args, result):
        """Extract the operator path to follow from tool args/result."""
        # Check for error results
        if isinstance(result, dict) and 'error' in result:
            return None

        # Tools that return the path in the result
        if tool_name == 'create_operator':
            return result.get('path') if isinstance(result, dict) else None

        if tool_name == 'build_network':
            # Follow the last created operator
            if isinstance(result, dict):
                created = result.get('created', [])
                if created:
                    last = created[-1]
                    return last.get('path') if isinstance(last, dict) else None
            return None

        if tool_name == 'annotation':
            if isinstance(result, dict):
                # Create mode: construct path from parent_path + name
                if 'parent_path' in result and 'name' in result:
                    return result['parent_path'].rstrip('/') + '/' + result['name']
                # Edit mode: path was in args
                return args.get('path')
            return None

        if tool_name == 'wiring':
            return args.get('to_path')

        # Most tools use args.path
        return args.get('path') or args.get('root_path')

    def _get_color_targets(self, tool_name, args, result):
        """Get list of operator paths to highlight."""
        # build_network: highlight ALL created ops. Must come before the
        # single-target fallback — _get_follow_target returns only the last
        # created op (used for the pan), which would otherwise flash just one.
        if tool_name == 'build_network' and isinstance(result, dict):
            created = result.get('created', [])
            paths = [c.get('path') for c in created
                     if isinstance(c, dict) and c.get('path')]
            if paths:
                return paths

        target = self._get_follow_target(tool_name, args, result)
        if target:
            return [target]

        return []

    # -----------------------------------------------------------------
    # Follow Pan Animation
    # -----------------------------------------------------------------

    def _trigger_follow(self, tool_name, args, result):
        """Center network editor on target op if Follow is active."""
        if not hasattr(self.ownerComp.par, 'Followactive'):
            return
        if not self.ownerComp.par.Followactive.eval():
            return

        # Reposition: smooth zoom-out only if operators go off-screen
        if tool_name == 'reposition_operators':
            comp_path = args.get('parent_path')
            if comp_path:
                self._trigger_reposition_zoom(comp_path)
            return

        # Home-on-COMP for listing/search/graph tools
        if tool_name in _HOME_TOOLS or (tool_name == 'get_connections' and args.get('graph')):
            comp_path = args.get('path') or args.get('root_path') or args.get('parent_path')
            if comp_path:
                self._trigger_home_on_comp(comp_path)
            return

        target_path = self._get_follow_target(tool_name, args, result)
        if not target_path:
            return

        target = op(target_path)
        if target is None:
            return

        target_parent = target.parent()
        if target_parent is None:
            return

        # Find network editor pane — prefer one already showing target network
        pane = None
        any_net_editor = None
        for p in ui.panes:
            if p.type == PaneType.NETWORKEDITOR:
                if any_net_editor is None:
                    any_net_editor = p
                if p.owner == target_parent:
                    pane = p
                    break

        navigated = False
        if pane is None and any_net_editor is not None:
            pane = any_net_editor
            pane.owner = target_parent
            navigated = True

        if pane is None:
            return

        # Calculate target position — center of the target op
        target_x = target.nodeX + target.nodeWidth / 2
        target_y = target.nodeY + target.nodeHeight / 2

        # Select the target op so its parameters are visible
        target.current = True
        target.selected = True

        steps = self._seconds_to_frames(self.ownerComp.par.Followtime.eval())

        if navigated:
            # Switched networks — defer snap to let pane settle
            self._follow_gen += 1
            gen = self._follow_gen
            self._follow_anim = {
                'parentPath': target_parent.path,
                'startX': target_x,
                'startY': target_y,
                'targetX': target_x,
                'targetY': target_y,
            }
            comp_esc = self.ownerComp.path.replace("'", "\\'")
            run(f"c = op('{comp_esc}'); c and c.FollowAnimStep({gen}, 1, 1)",
                delayRef=_delay_ref(), delayFrames=2)
            return

        # Same network — animate or snap
        start_x, start_y = pane.x, pane.y
        dx = target_x - start_x
        dy = target_y - start_y
        if abs(dx) < 5 and abs(dy) < 5:
            return

        self._follow_gen += 1
        gen = self._follow_gen

        if steps == 0:
            # Instant snap
            pane.x = target_x
            pane.y = target_y
            return

        self._follow_anim = {
            'parentPath': target_parent.path,
            'startX': start_x,
            'startY': start_y,
            'targetX': target_x,
            'targetY': target_y,
        }

        comp_esc = self.ownerComp.path.replace("'", "\\'")
        run(f"c = op('{comp_esc}'); c and c.FollowAnimStep({gen}, 1, {steps})",
            delayRef=_delay_ref(), delayFrames=1)

    def _trigger_home_on_comp(self, comp_path):
        """Navigate network editor into a COMP and animate zoom to fit."""
        comp = op(comp_path)
        if comp is None or not comp.isCOMP:
            return

        self._follow_gen += 1
        gen = self._follow_gen

        pane = None
        for p in ui.panes:
            if p.type == PaneType.NETWORKEDITOR:
                pane = p
                break
        if pane is None:
            return

        navigated = (pane.owner != comp)
        start_x, start_y, start_zoom = pane.x, pane.y, pane.zoom

        if navigated:
            pane.owner = comp

        self._home_anim = {
            'gen': gen,
            'compPath': comp_path,
            'startX': start_x,
            'startY': start_y,
            'startZoom': start_zoom,
            'navigated': navigated,
        }

        comp_esc = comp_path.replace("'", "\\'")
        owner_esc = self.ownerComp.path.replace("'", "\\'")

        run(f"p = next((p for p in ui.panes if p.type == PaneType.NETWORKEDITOR and p.owner == op('{comp_esc}')), None); p and p.home()",
            delayRef=_delay_ref(), delayFrames=1)
        run(f"c = op('{owner_esc}'); c and c.HomeAnimStart({gen})",
            delayRef=_delay_ref(), delayFrames=3)

    # -----------------------------------------------------------------
    # Reposition Zoom-Out
    # -----------------------------------------------------------------

    def _trigger_reposition_zoom(self, comp_path):
        """Smooth zoom-out if repositioned operators exceed visible area."""
        comp = op(comp_path)
        if comp is None or not comp.isCOMP:
            return

        # Find network editor pane — prefer one already showing this comp
        pane = None
        any_net_editor = None
        for p in ui.panes:
            if p.type == PaneType.NETWORKEDITOR:
                if any_net_editor is None:
                    any_net_editor = p
                if p.owner == comp:
                    pane = p
                    break

        navigated = False
        if pane is None and any_net_editor is not None:
            pane = any_net_editor
            pane.owner = comp
            navigated = True

        if pane is None:
            return

        self._follow_gen += 1
        gen = self._follow_gen

        if navigated:
            # Navigated into comp — use home-on-COMP flow (needs frames to settle)
            self._home_anim = {
                'gen': gen,
                'compPath': comp_path,
                'startX': pane.x,
                'startY': pane.y,
                'startZoom': pane.zoom,
                'navigated': True,
            }
            comp_esc = comp_path.replace("'", "\\'")
            owner_esc = self.ownerComp.path.replace("'", "\\'")
            run(f"p = next((p for p in ui.panes if p.type == PaneType.NETWORKEDITOR and p.owner == op('{comp_esc}')), None); p and p.home()",
                delayRef=_delay_ref(), delayFrames=1)
            run(f"c = op('{owner_esc}'); c and c.HomeAnimStart({gen})",
                delayRef=_delay_ref(), delayFrames=3)
            return

        # Already viewing this comp — zoom out only if needed
        self._home_anim = {
            'gen': gen,
            'compPath': comp_path,
            'startX': pane.x,
            'startY': pane.y,
            'startZoom': pane.zoom,
        }

        comp_esc = comp_path.replace("'", "\\'")
        owner_esc = self.ownerComp.path.replace("'", "\\'")
        # Frame 1: home() to compute target (async — values settle next frame)
        run(f"p = next((p for p in ui.panes if p.type == PaneType.NETWORKEDITOR and p.owner == op('{comp_esc}')), None); p and p.home()",
            delayRef=_delay_ref(), delayFrames=1)
        # Frame 2: read target, restore start, animate if zoom-out needed
        run(f"c = op('{owner_esc}'); c and c.RepositionZoomCalc({gen})",
            delayRef=_delay_ref(), delayFrames=2)

    def RepositionZoomCalc(self, gen):
        """Read home() target, restore start view, animate zoom-out if needed."""
        if gen != self._follow_gen:
            return
        anim = self._home_anim
        if anim is None or anim['gen'] != gen:
            return

        comp = op(anim['compPath'])
        if comp is None:
            return

        pane = None
        for p in ui.panes:
            if p.type == PaneType.NETWORKEDITOR and p.owner == comp:
                pane = p
                break
        if pane is None:
            return

        # Read where home() landed, then restore start immediately
        target_x, target_y, target_zoom = pane.x, pane.y, pane.zoom
        pane.x = anim['startX']
        pane.y = anim['startY']
        pane.zoom = anim['startZoom']

        # Only zoom out (lower zoom = wider view), never zoom in
        if target_zoom >= anim['startZoom']:
            return

        # Animate to target
        self._follow_anim = {
            'parentPath': anim['compPath'],
            'startX': anim['startX'],
            'startY': anim['startY'],
            'startZoom': anim['startZoom'],
            'targetX': target_x,
            'targetY': target_y,
            'targetZoom': target_zoom,
        }

        steps = self._seconds_to_frames(self.ownerComp.par.Followtime.eval())
        if steps == 0:
            pane.x = target_x
            pane.y = target_y
            pane.zoom = target_zoom
            return

        owner_esc = self.ownerComp.path.replace("'", "\\'")
        run(f"c = op('{owner_esc}'); c and c.FollowAnimStep({gen}, 1, {steps})",
            delayRef=_delay_ref(), delayFrames=1)

    # -----------------------------------------------------------------
    # Animation Callbacks (called by TD's run())
    # -----------------------------------------------------------------

    def FollowAnimStep(self, gen, step, total):
        """Per-frame pan/zoom update with ease-out cubic. Self-reschedules next step."""
        if gen != self._follow_gen:
            return
        anim = self._follow_anim
        if anim is None:
            return

        try:
            t = step / total
            # Ease-out cubic
            t = 1 - (1 - t) ** 3

            x = anim['startX'] + (anim['targetX'] - anim['startX']) * t
            y = anim['startY'] + (anim['targetY'] - anim['startY']) * t

            parent_op = op(anim['parentPath'])
            if parent_op is not None:
                for pane in ui.panes:
                    if pane.type == PaneType.NETWORKEDITOR and pane.owner == parent_op:
                        pane.x = x
                        pane.y = y
                        if 'startZoom' in anim and 'targetZoom' in anim:
                            zoom = anim['startZoom'] + (anim['targetZoom'] - anim['startZoom']) * t
                            pane.zoom = zoom
                        break
        except Exception:
            pass

        if step < total:
            owner_esc = self.ownerComp.path.replace("'", "\\'")
            run(f"c = op('{owner_esc}'); c and c.FollowAnimStep({gen}, {step + 1}, {total})",
                delayRef=_delay_ref(), delayFrames=1)

    def HomeAnimStart(self, gen):
        """Callback after pane.home() settles — read target, animate to it."""
        if gen != self._follow_gen:
            return
        anim = self._home_anim
        if anim is None or anim['gen'] != gen:
            return

        comp = op(anim['compPath'])
        if comp is None:
            return

        pane = None
        for p in ui.panes:
            if p.type == PaneType.NETWORKEDITOR and p.owner == comp:
                pane = p
                break
        if pane is None:
            return

        # Read target state (home() result)
        target_x, target_y, target_zoom = pane.x, pane.y, pane.zoom

        if anim['navigated']:
            anim['startX'] = target_x
            anim['startY'] = target_y
            anim['startZoom'] = target_zoom * 0.5

        dx = target_x - anim['startX']
        dy = target_y - anim['startY']
        dz = target_zoom - anim['startZoom']
        if abs(dx) < 5 and abs(dy) < 5 and abs(dz) < 0.01:
            return

        # Restore start position
        pane.x = anim['startX']
        pane.y = anim['startY']
        pane.zoom = anim['startZoom']

        self._follow_anim = {
            'parentPath': anim['compPath'],
            'startX': anim['startX'],
            'startY': anim['startY'],
            'startZoom': anim['startZoom'],
            'targetX': target_x,
            'targetY': target_y,
            'targetZoom': target_zoom,
        }

        steps = self._seconds_to_frames(self.ownerComp.par.Followtime.eval())
        if steps == 0:
            pane.x = target_x
            pane.y = target_y
            pane.zoom = target_zoom
            return

        owner_esc = self.ownerComp.path.replace("'", "\\'")
        run(f"c = op('{owner_esc}'); c and c.FollowAnimStep({gen}, 1, {steps})",
            delayRef=_delay_ref(), delayFrames=1)

    # -----------------------------------------------------------------
    # Color Flash Animation
    # -----------------------------------------------------------------

    def _trigger_color_flash(self, tool_name, args, result):
        """Flash target operator(s) with action-type color."""
        if not hasattr(self.ownerComp.par, 'Animatenodes'):
            return
        if not self.ownerComp.par.Animatenodes.eval():
            return

        category = _TOOL_CATEGORIES.get(tool_name)
        if category is None:
            return
        highlight = _HIGHLIGHT_COLORS.get(category)
        if highlight is None:
            return

        targets = self._get_color_targets(tool_name, args, result)

        steps = self._seconds_to_frames(self.ownerComp.par.Colortime.eval())
        if steps <= 0:
            return
        delay = self._seconds_to_frames(self.ownerComp.par.Colordelay.eval())
        comp_esc = self.ownerComp.path.replace("'", "\\'")

        for target_path in targets:
            if not target_path:
                continue
            target = op(target_path)
            if target is None:
                continue

            # Preserve original color across rapid-fire commands
            existing = self._color_anims.get(target_path)
            if existing:
                original = existing['original']
            else:
                original = tuple(target.color)

            # If tool explicitly sets color, that becomes the new original
            if tool_name in ('set_parameters', 'create_operator'):
                params = args.get('parameters', {})
                if isinstance(params, dict) and 'color' in params:
                    c = params['color']
                    if isinstance(c, (list, tuple)) and len(c) >= 3:
                        original = (c[0], c[1], c[2])

            self._color_gen += 1
            gen = self._color_gen

            self._color_anims[target_path] = {
                'original': original,
                'highlight': highlight,
                'gen': gen,
            }

            path_esc = target_path.replace("'", "\\'")
            run(f"c = op('{comp_esc}'); c and c.ColorAnimStep({gen}, '{path_esc}', 1, {steps})",
                delayRef=_delay_ref(), delayFrames=delay + 1)

    def ColorAnimStep(self, gen, op_path, step, total):
        """Per-frame color interpolation with smoothstep easing. Self-reschedules next step."""
        anim = self._color_anims.get(op_path)
        if anim is None or anim['gen'] != gen:
            return

        target = op(op_path)
        if target is None:
            self._color_anims.pop(op_path, None)
            return

        try:
            t = step / total

            # Quick fade in, hold, gentle fade out
            if t <= 0.15:
                mix = t / 0.15
            elif t <= 0.35:
                mix = 1.0
            else:
                mix = 1.0 - (t - 0.35) / 0.65

            # Smoothstep
            mix = mix * mix * (3.0 - 2.0 * mix)

            orig = anim['original']
            hl = anim['highlight']
            r = orig[0] + (hl[0] - orig[0]) * mix
            g = orig[1] + (hl[1] - orig[1]) * mix
            b = orig[2] + (hl[2] - orig[2]) * mix
            target.color = (r, g, b)
        except Exception:
            pass

        # Final step: exact restoration, end chain
        if step >= total:
            try:
                target.color = anim['original']
            except Exception:
                pass
            self._color_anims.pop(op_path, None)
            return

        # Continue: schedule next frame
        comp_esc = self.ownerComp.path.replace("'", "\\'")
        path_esc = op_path.replace("'", "\\'")
        run(f"c = op('{comp_esc}'); c and c.ColorAnimStep({gen}, '{path_esc}', {step + 1}, {total})",
            delayRef=_delay_ref(), delayFrames=1)
