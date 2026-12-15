"""
Main Dash application factory for interactivePCA.
"""

import json
import logging
import os
import pandas as pd
import dash
import dash_bootstrap_components as dbc
from dash import Input, Output, State, html

from .data_loader import load_eigenvec, load_annotation, merge_data, resolve_annotation_columns, resolve_column_set
from .plots import set_dataframe
from .utils import resolve_id_pattern
from .relaunch import schedule_relaunch
from .callbacks.setup import register_setup_callbacks, _compose_argv
from .layouts.setup import PRIMARY_ARGS
from .args import create_parser
from .components import load_aesthetics_file, merge_aesthetics, get_init_aesthetics, register_hover_update_callbacks
from .layouts import create_layout
from .callbacks import register_all_callbacks
from .callbacks.snapshot import register_snapshot_callback


def create_app(args):
    """
    Create and configure the Dash application.
    
    Args:
        args: Parsed command-line arguments
    
    Returns:
        Configured Dash app instance
    """
    logging.info("Creating Dash application...")
    
    # Load data only when an eigenvec is given. Otherwise the app starts as a
    # tab shell whose PCA/Annotation tabs host the file loaders (see
    # create_layout and callbacks.setup); the data-dependent callbacks are then
    # skipped and registered only after the user loads a file (which relaunches).
    # --setup forces the loader shell even with data given (Restart uses it to
    # return to the loaders with the previous arguments prefilled).
    if args.setup or not args.eigenvec:
        df = None
        pcs = []
        annotation = None
        annotation_desc = None
        annotation_cols = {}
        ANNOTATION_TIME = ANNOTATION_LAT = ANNOTATION_LONG = None
        show_annotation_table = show_map_plot = show_time_plot = False
        map_initially_visible = time_initially_visible = False
        init_selected_ids = []
        dropdown_group_list = ['none']
        dropdown_group_symbol_list = ['none']
        dropdown_list_continuous = []
        init_group = 'none'
        init_continuous = None
        init_aesthetics = {}
        has_embedded_annotation_cols = False
        init_session = None
        time_invert_columns = frozenset()
        time_rotate_columns = frozenset()
    else:
        logging.info("Loading data files...")

        # Load eigenvectors (required)
        eigenvec, pcs, eigenvec_id = load_eigenvec(args.eigenvec, args.eigenvecID, args.dim)

        # Load annotation
        annotation = None
        annotation_desc = None
        annotation_cols = {}
        # Whether the Annotation tab's "Use annotations from eigenvec file" button
        # has anything to offer — only relevant while that tab still shows its
        # loader (annotation_desc is None); stays False once real annotation data
        # (from either branch below) is actually loaded.
        has_embedded_annotation_cols = False

        if args.annotation:
            annotation, annotation_desc, annotation_cols = load_annotation(args.annotation, args)
            # The eigenvec file may itself carry extra (non-ID, non-dimension)
            # columns (e.g. it was also usable in single-file mode).
            dim_set = set(pcs)
            annot_cols = [c for c in eigenvec.columns if c != 'id' and c not in dim_set]
            if annot_cols and args.merge_embedded_annotation:
                # Add them alongside the annotation file's own columns instead of
                # discarding them — but a column already present in the file wins
                # over a same-named one embedded in the eigenvec, so the merge
                # below never sees a collision (which pandas would otherwise
                # silently resolve by suffixing both copies _x/_y).
                from .utils import make_unique_abbr
                abbrev = make_unique_abbr(annot_cols, max_length=args.col_abbrev)
                existing = set(annotation.columns)
                keep_cols = [c for c, ab in zip(annot_cols, abbrev) if ab not in existing]
                keep_abbrev = [ab for ab in abbrev if ab not in existing]
                skipped = [c for c in annot_cols if c not in keep_cols]
                if skipped:
                    logging.info(f"   Skipped {len(skipped)} eigenvec column(s) already present "
                                 f"in the annotation file: {', '.join(skipped)}.")
                if keep_cols:
                    eigenvec = eigenvec[['id'] + pcs + keep_cols]
                    eigenvec.rename(columns=dict(zip(keep_cols, keep_abbrev)), inplace=True)
                    extra_desc = pd.DataFrame({
                        'Abbreviation': keep_abbrev,
                        'Description': keep_cols,
                        'Type': ['continuous' if eigenvec[c].dtype.kind in 'fi' else 'categorical'
                                for c in keep_abbrev],
                        'N_levels': [eigenvec[c].nunique(dropna=False)
                                    if eigenvec[c].dtype.kind not in 'fi' else None
                                    for c in keep_abbrev]
                    })
                    extra_desc['Dropdown'] = [
                        'Yes' if ((typ == 'continuous') or
                                 ((typ == 'categorical') and (nlev <= args.max_factors)))
                        else ''
                        for typ, nlev in zip(extra_desc['Type'], extra_desc['N_levels'])
                    ]
                    annotation_desc = pd.concat([annotation_desc, extra_desc], ignore_index=True)
                    annotation_cols.update(resolve_annotation_columns(
                        annotation_desc, args, default_id=annotation_cols.get('id')
                    ))
                    logging.info(f"   Added {len(keep_cols)} eigenvec column(s) to the "
                                 f"annotation: {', '.join(keep_cols)}.")
                else:
                    eigenvec = eigenvec[['id'] + pcs]
            else:
                # Real annotation file only — drop the eigenvec's own extra
                # columns rather than merging them in — otherwise a same-named
                # column in both (e.g. "Region" in both the eigenvec file and
                # the annotation file) gets silently suffixed _x/_y by the join,
                # and every group/aesthetic/map lookup by that plain name breaks.
                eigenvec = eigenvec[['id'] + pcs]
        elif args.ignore_embedded_annotation:
            # The PCA tab's own "Load" button relaunches with this set, so a plain
            # eigenvec load stays coordinates-only even if the file has extra
            # columns — the Annotation tab is where the user opts into them.
            dim_set = set(pcs)
            annot_cols = [c for c in eigenvec.columns if c != 'id' and c not in dim_set]
            has_embedded_annotation_cols = bool(annot_cols)
            if annot_cols:
                logging.info(f"   {len(annot_cols)} extra column(s) in the eigenvec file were "
                             f"not loaded as annotation — use the Annotation tab to load them.")
        else:
            # Single-file mode: eigenvec already has annotation columns if they exist.
            # They live in the same table as the dimensions (one row per sample), so
            # there is nothing to merge — rename them to their abbreviations in place
            # and describe them the same way load_annotation() would. `annotation`
            # stays None: merge_data() then uses eigenvec as-is, avoiding a self-join
            # that would otherwise duplicate every annotation column as _x/_y.
            dim_set = set(pcs)
            annot_cols = [c for c in eigenvec.columns if c != 'id' and c not in dim_set]
            if annot_cols:
                from .utils import make_unique_abbr
                abbrev = make_unique_abbr(annot_cols, max_length=args.col_abbrev)
                # Create annotation_desc
                annotation_desc = pd.DataFrame({
                    'Abbreviation': abbrev,
                    'Description': annot_cols,
                    'Type': ['continuous' if eigenvec[c].dtype.kind in 'fi' else 'categorical'
                            for c in annot_cols],
                    'N_levels': [eigenvec[c].nunique(dropna=False) if eigenvec[c].dtype.kind not in 'fi'
                                else None for c in annot_cols]
                })
                annotation_desc['Dropdown'] = [
                    'Yes' if ((typ == 'continuous') or
                             ((typ == 'categorical') and (nlev <= args.max_factors)))
                    else ''
                    for typ, nlev in zip(annotation_desc['Type'], annotation_desc['N_levels'])
                ]
                eigenvec.rename(columns=dict(zip(annot_cols, abbrev)), inplace=True)
                annotation_cols.update(
                    resolve_annotation_columns(annotation_desc, args, default_id='id')
                )
                logging.info(f"   Extracted {len(annot_cols)} annotation columns from eigenvec file.")
                if 'longitude' in annotation_cols and 'latitude' in annotation_cols:
                    logging.info(f"   Found geographic coordinates: lat='{annotation_cols['latitude']}', "
                                 f"lon='{annotation_cols['longitude']}'.")
                if 'time' in annotation_cols:
                    logging.info(f"   Found time column: '{annotation_cols['time']}'.")

        # Merge data
        df = merge_data(
            eigenvec,
            annotation,
            eigenvec_id_col='id',
            annotation_id_col=annotation_cols.get('id'),
        )

        # Restrict which samples are loaded at all, if requested — unmatched
        # IDs never enter df (not merely left unselected), so every panel,
        # the PCA itself, and the table only ever see this subset.
        if args.subsetID:
            if os.path.isfile(args.subsetID):
                try:
                    with open(args.subsetID, 'r') as f:
                        keep_ids = set(line.rstrip('\n') for line in f)
                except (OSError, UnicodeDecodeError) as exc:
                    raise ValueError(f"Could not read --subsetID file '{args.subsetID}': {exc}") from exc
            else:
                # Each ";"- or ","-separated token is matched via fnmatch, so
                # a plain ID (no wildcard chars) still keeps itself exactly,
                # a pattern like "*.SG" expands to every matching sample, and
                # a "!"-prefixed token (e.g. "!*.DG") excludes its matches.
                keep_ids = resolve_id_pattern(args.subsetID, df['id'].tolist())
            n_before = len(df)
            df = df[df['id'].isin(keep_ids)].reset_index(drop=True)
            logging.info(f"Restricted to {len(df)} of {n_before} samples via --subsetID.")

        # Set global DataFrame in plots module
        set_dataframe(df)

        # Get annotation columns
        ANNOTATION_TIME = annotation_cols.get('time')
        ANNOTATION_LAT = annotation_cols.get('latitude')
        ANNOTATION_LONG = annotation_cols.get('longitude')
        show_annotation_table = annotation_desc is not None
        # The map/time panels (and their callbacks) exist whenever there's
        # annotation data to pick columns from — not only when --latitude/
        # --longitude/--time happen to already resolve to real columns. That
        # lets the Settings 2 tab assign those columns live, with no restart.
        # Whether a resolved column was actually GIVEN only decides whether
        # the panel starts out visible (map_initially_visible/
        # time_initially_visible, below) — not whether it exists at all.
        show_map_plot = show_annotation_table
        show_time_plot = show_annotation_table
        map_initially_visible = (
            show_annotation_table
            and ANNOTATION_LAT is not None
            and ANNOTATION_LONG is not None
            and ANNOTATION_LAT in df.columns
            and ANNOTATION_LONG in df.columns
        )
        time_initially_visible = (
            show_annotation_table
            and ANNOTATION_TIME is not None
            and ANNOTATION_TIME in df.columns
        )

        # Initialize selected IDs
        if args.selectedID:
            if os.path.isfile(args.selectedID):
                try:
                    with open(args.selectedID, 'r') as f:
                        init_selected_ids = [line.rstrip('\n') for line in f]
                except (OSError, UnicodeDecodeError) as exc:
                    raise ValueError(f"Could not read --selectedID file '{args.selectedID}': {exc}") from exc
                valid_ids = set(df['id'].tolist())
                init_selected_ids = [sid for sid in init_selected_ids if sid in valid_ids]
            else:
                # Each ";"- or ","-separated token is matched via fnmatch, so
                # a plain ID (no wildcard chars) still selects itself exactly,
                # a pattern like "*.SG" expands to every matching sample, and
                # a "!"-prefixed token (e.g. "!*.DG") excludes its matches.
                init_selected_ids = list(resolve_id_pattern(args.selectedID, df['id'].tolist()))
        else:
            init_selected_ids = df['id'].tolist()

        logging.info(f"Selected {len(init_selected_ids)} of {len(df)} samples")

        # Initialize grouping options
        dropdown_group_list = ['none']
        dropdown_group_symbol_list = ['none']
        if annotation_desc is not None:
            # Add columns suitable for grouping
            grouping_cols = annotation_desc.loc[
                annotation_desc['Dropdown'] == 'Yes',
                'Abbreviation'
            ].tolist()
            dropdown_group_list.extend(grouping_cols)
            # Shape grouping: categorical columns only (no PCs, no continuous)
            dropdown_group_symbol_list.extend(
                col for col in grouping_cols
                if col in df.columns and df[col].dtype.kind not in 'fi'
            )

        # Include PCs as grouping options (color only, not shape)
        for pc in pcs:
            if pc not in dropdown_group_list:
                dropdown_group_list.append(pc)

        # --group may be given as the raw annotation column name (as picked in
        # the GUI's "Group / colour column" dropdown, or typed on the CLI) or
        # already as its abbreviated working name. Every other annotation
        # field (--latitude/--longitude/--time/--annotationID) is resolved
        # raw-name-to-abbreviation via get_abbr_of (data_loader.
        # resolve_annotation_columns) — --group wasn't, so a column long
        # enough to get abbreviated (e.g. "Archeological Culture" ->
        # "Archeological_C") silently fell back to no grouping at all.
        resolved_group = args.group
        if resolved_group and resolved_group not in dropdown_group_list and annotation_desc is not None:
            from .utils import get_abbr_of
            resolved_group = get_abbr_of(
                args.group, annotation_desc['Description'].tolist(),
                annotation_desc['Abbreviation'].tolist()
            )
        init_group = resolved_group if resolved_group and resolved_group in dropdown_group_list else dropdown_group_list[0]

        # Which continuous columns' time-plot x-axis starts reversed (BP dates
        # etc.) — defaults to just the resolved --time column (the old,
        # single-column behaviour) unless --time-invert-columns opts into an
        # explicit list; see data_loader.resolve_column_set.
        time_invert_columns = resolve_column_set(
            args.time_invert_columns, annotation_desc, fallback_columns=(ANNOTATION_TIME,)
        )
        # Which continuous columns' time-plot starts with x/y swapped — no
        # implicit default (unlike time_invert_columns above), just whatever
        # --time-rotate-columns explicitly lists.
        time_rotate_columns = resolve_column_set(args.time_rotate_columns, annotation_desc)

        # Initialize continuous variable options
        dropdown_list_continuous = []
        init_continuous = ANNOTATION_TIME
        if annotation_desc is not None:
            dropdown_list_continuous = annotation_desc.loc[
                annotation_desc['Type'] == 'continuous',
                'Abbreviation'
            ].tolist()
            if dropdown_list_continuous and ANNOTATION_TIME not in dropdown_list_continuous:
                init_continuous = dropdown_list_continuous[0] if dropdown_list_continuous else None

        # Initialize aesthetics from parameters
        init_aesthetics = get_init_aesthetics(args, init_group, df)

        # Load aesthetics from file if provided (overrides parameter defaults)
        if args.aesthetics_file:
            file_aesthetics = load_aesthetics_file(args.aesthetics_file)
            if file_aesthetics and init_group in file_aesthetics:
                # Merge file aesthetics with parameter-based defaults
                init_aesthetics = merge_aesthetics(init_aesthetics, file_aesthetics[init_group])

        # Load a saved view (--session), applied client-side once the page
        # loads (see callbacks/session.py:apply_saved_session) rather than
        # threaded through the layout, so it can override any field without
        # every layout function needing a new parameter for it.
        init_session = None
        if args.session:
            if os.path.isfile(args.session):
                try:
                    with open(args.session, 'r') as f:
                        init_session = json.load(f)
                except Exception as exc:  # noqa: BLE001
                    logging.warning("Could not read session file '%s': %s", args.session, exc)
            else:
                logging.warning("Session file not found: %s", args.session)

    # Create Dash app
    # maplibre-gl is loaded fresh here (not Plotly's own bundled copy, which
    # is an older build with no globe/terrain support — see
    # register_globe_callbacks' own module docstring) for the "3D globe"
    # basemap option, a standalone MapLibre instance rendered outside
    # Plotly's figure system entirely. Pinned to 5.24.0 specifically:
    # getProjection()/setProjection() (confirmed via that version's own
    # .d.ts) don't exist at all in 4.x, and 6.0.0+ dropped the plain
    # <script>-tag UMD build entirely (dist/maplibre-gl.js 404s — it's
    # ESM-only, dist/maplibre-gl.mjs, which external_scripts can't load the
    # way this app needs window.maplibregl available synchronously) — 5.24.0
    # (the latest 5.x) is the newest version with both.
    app = dash.Dash(
        __name__,
        external_stylesheets=[dbc.themes.BOOTSTRAP,
                              'https://unpkg.com/maplibre-gl@5.24.0/dist/maplibre-gl.css'],
        external_scripts=['https://unpkg.com/maplibre-gl@5.24.0/dist/maplibre-gl.js'],
        suppress_callback_exceptions=True
    )
    app.title = 'interactivePCA'

    # Build layout
    layout_data = create_layout(
        args, df, pcs,
        annotation_desc, ANNOTATION_TIME, ANNOTATION_LAT, ANNOTATION_LONG,
        init_selected_ids, init_group, init_continuous, init_aesthetics,
        dropdown_group_list, dropdown_list_continuous,
        dropdown_group_symbol_list=dropdown_group_symbol_list,
        has_embedded_annotation_cols=has_embedded_annotation_cols,
        init_session=init_session,
        map_initially_visible=map_initially_visible,
        time_initially_visible=time_initially_visible,
        time_invert_columns=time_invert_columns,
        time_rotate_columns=time_rotate_columns,
        init_pc_x=args.pc_x,
        init_pc_y=args.pc_y,
        init_pc_z=args.pc_z,
        init_time_viz_mode=args.time_viz_mode,
        init_time_bin_size=args.time_bin_size,
    )
    app.layout = layout_data['layout']

    # Register tab switching callback using clientside callback for better performance
    app.clientside_callback(
        """
        function(active_tab) {
            // Hide all tab content divs
            const tabs = ['pca_tab', 'annotation_tab', 'settings_tab', 'help_tab'];
            tabs.forEach(function(tab) {
                const el = document.getElementById(tab + '_content');
                if (el) {
                    el.style.display = (tab === active_tab) ? 'block' : 'none';
                }
            });
            return window.dash_clientside.no_update;
        }
        """,
        Output('tabs-content', 'children'),
        Input('tabs', 'value')
    )
    
    # Register resizer functionality for draggable panes
    app.clientside_callback(
        """
        function() {
            // Initialize resizers on page load
            setTimeout(function() {
                const resizers = document.querySelectorAll('[id$="-resizer"]');
                
                resizers.forEach(function(resizer) {
                    if (resizer.dataset.initialized === 'true') return;
                    resizer.dataset.initialized = 'true';
                    
                    // Determine if this is a vertical or horizontal resizer
                    const isVertical = resizer.id.includes('vertical');
                    
                    resizer.addEventListener('mousedown', function(e) {
                        e.preventDefault();
                        const container = resizer.parentElement;
                        const children = Array.from(container.children);
                        const resizerIndex = children.indexOf(resizer);
                        
                        if (resizerIndex > 0 && resizerIndex < children.length - 1) {
                            const before = children[resizerIndex - 1];
                            const after = children[resizerIndex + 1];
                            let lastBeforePercent = null;

                            function persistSize() {
                                // Remember the final split so "Save view" can
                                // capture it — only on release, not per pixel.
                                if (lastBeforePercent == null) return;
                                if (!(window.dash_clientside && window.dash_clientside.set_props)) return;
                                window._paneSizes = window._paneSizes || {};
                                window._paneSizes[resizer.id] = lastBeforePercent;
                                window.dash_clientside.set_props(
                                    'pane-sizes-store', {data: Object.assign({}, window._paneSizes)}
                                );
                            }

                            if (isVertical) {
                                // Handle vertical resizer (width-based)
                                let startX = e.clientX;
                                let startWidth = before.offsetWidth;
                                const containerWidth = container.offsetWidth;
                                const resizerWidth = 8;

                                function handleMouseMove(moveEvent) {
                                    const deltaX = moveEvent.clientX - startX;
                                    const newWidth = startWidth + deltaX;
                                    const minSize = 10; // pixels minimum on each side
                                    const availableWidth = containerWidth - resizerWidth;
                                    // Constrain so both sides have at least minSize pixels
                                    const beforePx = Math.max(minSize, Math.min(availableWidth - minSize, newWidth));
                                    const beforePercent = (beforePx / availableWidth) * 100;
                                    const afterPercent = 100 - beforePercent;
                                    lastBeforePercent = beforePercent;

                                    before.style.flex = `0 0 ${beforePercent}%`;
                                    after.style.flex = `0 0 ${afterPercent}%`;
                                }

                                function handleMouseUp() {
                                    document.removeEventListener('mousemove', handleMouseMove);
                                    document.removeEventListener('mouseup', handleMouseUp);
                                    persistSize();
                                }

                                document.addEventListener('mousemove', handleMouseMove);
                                document.addEventListener('mouseup', handleMouseUp);
                            } else {
                                // Handle horizontal resizer (height-based)
                                let startY = e.clientY;
                                let startHeight = before.offsetHeight;
                                const containerHeight = container.offsetHeight;
                                const resizerHeight = 8;

                                function handleMouseMove(moveEvent) {
                                    const deltaY = moveEvent.clientY - startY;
                                    const newHeight = startHeight + deltaY;
                                    const minSize = 10; // pixels minimum on each side
                                    const availableHeight = containerHeight - resizerHeight;
                                    // Constrain so both sides have at least minSize pixels
                                    const beforePx = Math.max(minSize, Math.min(availableHeight - minSize, newHeight));
                                    const beforePercent = (beforePx / availableHeight) * 100;
                                    const afterPercent = 100 - beforePercent;
                                    lastBeforePercent = beforePercent;

                                    before.style.flex = `0 0 ${beforePercent}%`;
                                    after.style.flex = `0 0 ${afterPercent}%`;
                                }

                                function handleMouseUp() {
                                    document.removeEventListener('mousemove', handleMouseMove);
                                    document.removeEventListener('mouseup', handleMouseUp);
                                    persistSize();
                                }

                                document.addEventListener('mousemove', handleMouseMove);
                                document.addEventListener('mouseup', handleMouseUp);
                            }
                        }
                    });
                });
            }, 100);
            
            return null;
        }
        """,
        Output('tabs-content', 'data-resizers-init', allow_duplicate=True),
        Input('tabs', 'value'),
        prevent_initial_call='initial_duplicate'
    )

    # Make the aesthetics panel draggable by its title bar. Wired off the
    # panel's own className (toggled open/closed — see
    # callbacks/aesthetics.py:toggle_aesthetics_modal) so the listener is
    # attached the first time it's shown; a dataset flag keeps re-attachment
    # a no-op on every later toggle. Position is set directly via
    # style.left/style.top (never through a Dash Output), which is exactly
    # why visibility uses className instead of `style` — see
    # assets/draggable_panel.css.
    app.clientside_callback(
        """
        function(class_name) {
            var panel = document.getElementById('aesthetics-modal');
            var titlebar = document.getElementById('aesthetics-modal-titlebar');
            if (!panel || !titlebar || titlebar.dataset.dragInit === 'true') {
                return window.dash_clientside.no_update;
            }
            titlebar.dataset.dragInit = 'true';

            titlebar.addEventListener('mousedown', function(e) {
                if (e.target.closest('button')) return;  // don't drag via the close (x)
                e.preventDefault();
                var rect = panel.getBoundingClientRect();
                // Switch from centered (left:50%; transform) to an explicit
                // pixel position so dragging moves it from where it visually is.
                panel.style.left = rect.left + 'px';
                panel.style.top = rect.top + 'px';
                panel.style.transform = 'none';
                var startX = e.clientX, startY = e.clientY;
                var origLeft = rect.left, origTop = rect.top;

                function handleMouseMove(moveEvent) {
                    panel.style.left = (origLeft + moveEvent.clientX - startX) + 'px';
                    panel.style.top = (origTop + moveEvent.clientY - startY) + 'px';
                }
                function handleMouseUp() {
                    document.removeEventListener('mousemove', handleMouseMove);
                    document.removeEventListener('mouseup', handleMouseUp);
                }
                document.addEventListener('mousemove', handleMouseMove);
                document.addEventListener('mouseup', handleMouseUp);
            });
            return window.dash_clientside.no_update;
        }
        """,
        Output('aesthetics-drag-dummy', 'data'),
        Input('aesthetics-modal', 'className'),
        prevent_initial_call=True,
    )

    # ── Snapshot export ───────────────────────────────────────────────────
    register_snapshot_callback(app)

    # ── Restart ─────────────────────────────────────────────────────────────
    # Relaunch the process with no data (just the port) to return to the setup
    # tab shell. The reload poller is registered in register_setup_callbacks.
    @app.callback(
        Output('relaunch-store', 'data', allow_duplicate=True),
        Output('restart-status', 'children'),
        Input('restart-btn', 'n_clicks'),
        prevent_initial_call=True,
    )
    def _restart(n_clicks):
        if not n_clicks:
            return dash.no_update, dash.no_update
        port = getattr(args, 'server_port', 8050)
        # Relaunch into an empty loader shell — identical to starting the
        # server fresh with no data arguments (just the file-path inputs, no
        # prefilled columns/Load button). Non-data settings (port, --dev,
        # point styling, ...) carry over; only the eigenvec/annotation fields
        # are dropped.
        values = {a.dest: getattr(args, a.dest, None)
                  for a in create_parser()._actions
                  if a.option_strings and a.dest not in ('help', 'setup')
                  and a.dest not in PRIMARY_ARGS}
        argv = _compose_argv(values) + ['--setup']
        # Ensure server_port is always included in the relaunch
        if '--server-port' not in argv:
            argv.extend(['--server-port', str(port)])
        schedule_relaunch(argv)
        # The only visible sign anything happened until the page reloads
        # itself (relaunch.py's POLLER_JS) a couple of seconds later.
        spinner = html.Span(dbc.Spinner(size='sm', color='danger'), title='Restarting…')
        return {'go': True, 'port': port}, spinner

    # ── Map shape icons ─────────────────────────────────────────────────────
    # The MapLibre basemap ships no sprite, so non-'circle' marker symbols
    # (triangles, stars, …) cannot be drawn by default. This clientside
    # callback generates each symbol as an SDF icon on a canvas and registers
    # it on the underlying map, both proactively and via the styleimagemissing
    # event, so shape grouping renders on the map tinted by the group colour.
    # It degrades to a no-op (circles only) if the map internals are unavailable.
    if show_map_plot:
        app.clientside_callback(
            """
            function(_fig) {
                var NO_UPDATE = window.dash_clientside.no_update;
                try {
                    var el = document.getElementById('pca-map-plot');
                    if (!el) return NO_UPDATE;
                    var div = el.data ? el : (el.querySelector && el.querySelector('.js-plotly-plot'));
                    if (!div || !div._fullLayout) return NO_UPDATE;

                    // Plotly.react cannot reliably switch a graph between the
                    // 'map' (MapLibre) and 'geo' subplot systems in place, so the
                    // basemap toggle sometimes leaves the old subplot rendered.
                    // Detect that mismatch and force a clean redraw.
                    if (_fig && _fig.data) {
                        var wantGeo = _fig.data.some(function(t) { return t.type === 'scattergeo'; });
                        var wantMap = _fig.data.some(function(t) {
                            return t.type === 'scattermap' || t.type === 'scattermapbox'; });
                        var haveGeo = !!div._fullLayout.geo;
                        var haveMap = !!div._fullLayout.map;
                        if ((wantGeo && !haveGeo) || (wantMap && !haveMap)) {
                            Plotly.newPlot(div, _fig.data, _fig.layout, _fig.config || {});
                        }
                    }

                    if (!div._fullLayout.map || !div._fullLayout.map._subplot) return NO_UPDATE;
                    var map = div._fullLayout.map._subplot.map;
                    if (!map || !map.addImage) return NO_UPDATE;

                    var S = 64;
                    function draw(kind) {
                        var c = document.createElement('canvas'); c.width = S; c.height = S;
                        var x = c.getContext('2d'); x.clearRect(0, 0, S, S);
                        x.fillStyle = '#ffffff';
                        var m = S * 0.14, a = S - m, cx = S / 2, cy = S / 2;
                        x.beginPath();
                        if (kind === 'triangle-up') { x.moveTo(cx, m); x.lineTo(a, a); x.lineTo(m, a); x.closePath(); x.fill(); }
                        else if (kind === 'triangle-down') { x.moveTo(m, m); x.lineTo(a, m); x.lineTo(cx, a); x.closePath(); x.fill(); }
                        else if (kind === 'square') { x.fillRect(m, m, a - m, a - m); }
                        else if (kind === 'diamond') { x.moveTo(cx, m); x.lineTo(a, cy); x.lineTo(cx, a); x.lineTo(m, cy); x.closePath(); x.fill(); }
                        else if (kind === 'cross') { var t = S * 0.16; x.fillRect(cx - t, m, 2 * t, a - m); x.fillRect(m, cy - t, a - m, 2 * t); }
                        else if (kind === 'star') {
                            var spikes = 5, or = S * 0.42, ir = S * 0.18, rot = -Math.PI / 2, step = Math.PI / spikes;
                            x.moveTo(cx + Math.cos(rot) * or, cy + Math.sin(rot) * or);
                            for (var i = 0; i < spikes; i++) {
                                rot += step; x.lineTo(cx + Math.cos(rot) * ir, cy + Math.sin(rot) * ir);
                                rot += step; x.lineTo(cx + Math.cos(rot) * or, cy + Math.sin(rot) * or);
                            }
                            x.closePath(); x.fill();
                        } else { x.arc(cx, cy, S * 0.34, 0, 2 * Math.PI); x.fill(); }
                        var img = x.getImageData(0, 0, S, S);
                        return { width: S, height: S, data: new Uint8Array(img.data.buffer) };
                    }

                    // Plotly requests map icons as '<symbol>-15'.
                    var kinds = {
                        'circle-15': 'circle', 'square-15': 'square', 'diamond-15': 'diamond',
                        'triangle-up-15': 'triangle-up', 'triangle-down-15': 'triangle-down',
                        'star-15': 'star', 'cross-15': 'cross'
                    };
                    // pixelRatio makes the 64px canvas behave as a ~15px icon so
                    // Plotly's maki '-15' sizing renders icons at roughly the same
                    // pixel size as native 'circle' markers.
                    var PR = S / 15;
                    if (!map.__simIconsBound) {
                        map.__simIconsBound = true;
                        map.on('styleimagemissing', function(e) {
                            var id = e.id;
                            if (!kinds[id] || map.hasImage(id)) return;
                            map.addImage(id, draw(kinds[id]), { sdf: true, pixelRatio: PR });
                        });
                    }
                    // Register every icon proactively so future renders find them.
                    // The bound styleimagemissing handler covers anything still
                    // missing mid-render. We deliberately do NOT call
                    // Plotly.restyle here: mutating the Dash-managed graph outside
                    // Dash desyncs dcc.Graph and stops later figure updates (e.g.
                    // switching to a continuous colour scale) from being applied.
                    Object.keys(kinds).forEach(function(id) {
                        if (!map.hasImage(id)) { map.addImage(id, draw(kinds[id]), { sdf: true, pixelRatio: PR }); }
                    });
                } catch (err) { /* map internals unavailable — circles only */ }
                return NO_UPDATE;
            }
            """,
            Output('hover-sync-dummy', 'data', allow_duplicate=True),
            Input('pca-map-plot', 'figure'),
            prevent_initial_call='initial_duplicate',
        )

        # Globe (3D) basemap: init/show/hide + keep in sync with the point
        # data callbacks/globe.py prepares. See that module's own docstring
        # for why this is a standalone MapLibre instance (loaded fresh from a
        # CDN, see this file's Dash() constructor) rather than anything going
        # through Plotly's figure system — the visibility toggle between it
        # and the Plotly dcc.Graph ('pca-map-plot') is consolidated into this
        # same callback (rather than a separate one) so init/resize always
        # happens right after the container is actually shown, never racing
        # a second callback doing the show/hide.
        app.clientside_callback(
            """
            function(mapType, pointsData, globeStyle, relief, preservedView) {
                var NO_UPDATE = window.dash_clientside.no_update;
                try {
                    var plotlyEl = document.getElementById('pca-map-plot');
                    var globeEl = document.getElementById('pca-globe-plot');
                    if (!globeEl) return NO_UPDATE;

                    var isGlobe = (mapType === 'globe3d');
                    if (plotlyEl) plotlyEl.style.display = isGlobe ? 'none' : 'block';
                    globeEl.style.display = isGlobe ? 'block' : 'none';
                    if (!isGlobe) return NO_UPDATE;
                    if (!window.maplibregl) return NO_UPDATE;  // CDN script not loaded yet

                    var hasRelief = !!(relief && relief.indexOf('relief') !== -1);

                    // The flat map and the globe use fundamentally different
                    // projections (Mercator/equirectangular vs a real 3D
                    // sphere), so there is no exact zoom/scale to carry over
                    // between them — but both can at least centre on the
                    // same point. preservedView (map-view-store) is the same
                    // lon/lat bounding box the flat map's own relayoutData
                    // capture (further down this file) and this globe's own
                    // 'moveend' handler (below) write to — whichever basemap
                    // was interacted with last, so either direction picks up
                    // the other's last position.
                    var initCenter = [10, 25], initZoom = 1.3;
                    if (preservedView) {
                        var lon0 = preservedView.lon0, lat0 = preservedView.lat0,
                            lon1 = preservedView.lon1, lat1 = preservedView.lat1;
                        if ([lon0, lat0, lon1, lat1].every(function(v) { return v != null; })) {
                            initCenter = [(lon0 + lon1) / 2, (lat0 + lat1) / 2];
                            var lonSpan = Math.max(Math.abs(lon1 - lon0), 0.01);
                            // Rough flat-span -> globe-zoom translation (the
                            // two don't share a zoom scale) clamped to a
                            // sane range rather than trusted exactly.
                            initZoom = Math.max(0.5, Math.min(Math.log2(360 / lonSpan) - 1, 6));
                        }
                    }

                    // Toggles pre-created layers' visibility — shared by the
                    // fresh-init path below and every later change to the
                    // style/relief controls, so there is one place that knows
                    // how those two map onto layer state.
                    function applyGlobeOptions(map) {
                        if (!map.getLayer('simOsmLayer')) return;  // layers not added yet
                        map.setLayoutProperty('simOsmLayer', 'visibility',
                                              globeStyle === 'street' ? 'visible' : 'none');
                        map.setLayoutProperty('simSatelliteLayer', 'visibility',
                                              globeStyle === 'satellite' ? 'visible' : 'none');
                        map.setLayoutProperty('simPhysicalLayer', 'visibility',
                                              globeStyle === 'physical' ? 'visible' : 'none');
                        map.setLayoutProperty('simHillshade', 'visibility',
                                              hasRelief ? 'visible' : 'none');
                    }

                    // One shared SDF icon per non-circle marker shape, drawn
                    // once on the globe's own MapLibre instance (a separate
                    // GL context from Plotly's — the icons it registers on
                    // pca-map-plot's internal map, above, are not visible
                    // here). Plain ids (no Plotly-style '-15' suffix) since
                    // this icon-image expression is ours to define.
                    function registerGlobeIcons(map) {
                        if (map.__simIconsBound) return;
                        map.__simIconsBound = true;
                        var S = 64, PR = S / 15;
                        function draw(kind) {
                            var c = document.createElement('canvas'); c.width = S; c.height = S;
                            var x = c.getContext('2d'); x.clearRect(0, 0, S, S);
                            x.fillStyle = '#ffffff';
                            var m = S * 0.14, a = S - m, cx = S / 2, cy = S / 2;
                            x.beginPath();
                            if (kind === 'triangle-up') { x.moveTo(cx, m); x.lineTo(a, a); x.lineTo(m, a); x.closePath(); x.fill(); }
                            else if (kind === 'triangle-down') { x.moveTo(m, m); x.lineTo(a, m); x.lineTo(cx, a); x.closePath(); x.fill(); }
                            else if (kind === 'square') { x.fillRect(m, m, a - m, a - m); }
                            else if (kind === 'diamond') { x.moveTo(cx, m); x.lineTo(a, cy); x.lineTo(cx, a); x.lineTo(m, cy); x.closePath(); x.fill(); }
                            else if (kind === 'cross') { var t = S * 0.16; x.fillRect(cx - t, m, 2 * t, a - m); x.fillRect(m, cy - t, a - m, 2 * t); }
                            else if (kind === 'star') {
                                var spikes = 5, or_ = S * 0.42, ir = S * 0.18, rot = -Math.PI / 2, step = Math.PI / spikes;
                                x.moveTo(cx + Math.cos(rot) * or_, cy + Math.sin(rot) * or_);
                                for (var i = 0; i < spikes; i++) {
                                    rot += step; x.lineTo(cx + Math.cos(rot) * ir, cy + Math.sin(rot) * ir);
                                    rot += step; x.lineTo(cx + Math.cos(rot) * or_, cy + Math.sin(rot) * or_);
                                }
                                x.closePath(); x.fill();
                            } else { x.arc(cx, cy, S * 0.34, 0, 2 * Math.PI); x.fill(); }
                            var img = x.getImageData(0, 0, S, S);
                            return { width: S, height: S, data: new Uint8Array(img.data.buffer) };
                        }
                        ['square', 'diamond', 'triangle-up', 'triangle-down', 'star', 'cross'].forEach(function(kind) {
                            if (!map.hasImage(kind)) map.addImage(kind, draw(kind), { sdf: true, pixelRatio: PR });
                        });
                    }

                    if (!window._simGlobeMap) {
                        var map = new maplibregl.Map({
                            container: globeEl,
                            style: {
                                version: 8,
                                sources: {
                                    'simOsm': {
                                        type: 'raster',
                                        tiles: ['https://tile.openstreetmap.org/{z}/{x}/{y}.png'],
                                        tileSize: 256,
                                        attribution: '&copy; OpenStreetMap contributors'
                                    },
                                    // Esri's free, keyless World Imagery service — note the
                                    // {z}/{y}/{x} order, the ArcGIS REST tile convention
                                    // (NOT the usual {z}/{x}/{y} XYZ order OSM/most raster
                                    // sources use).
                                    'simSatellite': {
                                        type: 'raster',
                                        tiles: ['https://server.arcgisonline.com/ArcGIS/rest/services/' +
                                                'World_Imagery/MapServer/tile/{z}/{y}/{x}'],
                                        tileSize: 256,
                                        attribution: 'Esri, Maxar, Earthstar Geographics'
                                    },
                                    // Esri's free, keyless natural-earth "physical" map —
                                    // a naturalistic terrain tint rather than streets or
                                    // satellite imagery. Same ArcGIS REST {z}/{y}/{x}
                                    // tile order as World_Imagery above. This service only
                                    // has tiles up to zoom 8 (checked its own ?f=json
                                    // tileInfo.lods — a small-scale reference layer, not
                                    // meant for close zoom) — maxzoom tells MapLibre to
                                    // stop requesting (non-existent, blank) tiles past
                                    // that and instead overzoom/upscale the level-8 tile,
                                    // rather than showing nothing while zoomed in close.
                                    'simPhysical': {
                                        type: 'raster',
                                        tiles: ['https://server.arcgisonline.com/ArcGIS/rest/services/' +
                                                'World_Physical_Map/MapServer/tile/{z}/{y}/{x}'],
                                        tileSize: 256,
                                        maxzoom: 8,
                                        attribution: 'Esri, USGS, NOAA'
                                    },
                                    // AWS's free, keyless open terrain-RGB ("Terrarium"
                                    // encoding) tiles — real elevation data, no API key.
                                    'simTerrain': {
                                        type: 'raster-dem',
                                        tiles: ['https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png'],
                                        tileSize: 256,
                                        encoding: 'terrarium',
                                        maxzoom: 15
                                    }
                                },
                                // All base/relief layers are always present —
                                // applyGlobeOptions (called once right below, and
                                // again on every later control change) picks which
                                // ones are actually visible, rather than adding and
                                // removing layers/sources on every toggle.
                                layers: [
                                    {id: 'simOsmLayer', type: 'raster', source: 'simOsm'},
                                    {id: 'simSatelliteLayer', type: 'raster', source: 'simSatellite'},
                                    {id: 'simPhysicalLayer', type: 'raster', source: 'simPhysical'},
                                    // Shaded relief from the same DEM, visible at every
                                    // zoom (the 3D 'terrain' displacement below only
                                    // reads as relief once zoomed in close).
                                    {id: 'simHillshade', type: 'hillshade', source: 'simTerrain',
                                     paint: {'hillshade-exaggeration': 0.7}}
                                ],
                                terrain: {source: 'simTerrain', exaggeration: 1.3},
                                // This build (5.24.0) has a public setProjection()
                                // too (the imperative call in 'load' below is
                                // belt-and-braces) but globe is also settable
                                // declaratively, right here, as part of the style.
                                projection: {type: 'globe'}
                            },
                            center: initCenter,
                            zoom: initZoom,
                        });
                        window._simGlobeMap = map;
                        window._simGlobeReady = false;

                        if (window.ResizeObserver) {
                            new ResizeObserver(function() { map.resize(); }).observe(globeEl);
                        }

                        var hoverPopup = new maplibregl.Popup({
                            closeButton: false, closeOnClick: false, offset: 10,
                        });

                        map.on('load', function() {
                            // Redundant with the declarative style.projection
                            // above (confirmed both exist in 5.24.0) — belt and
                            // braces, in case only one of the two actually
                            // takes effect for some reason.
                            try { map.setProjection({type: 'globe'}); } catch (e) { /* ignore */ }
                            applyGlobeOptions(map);
                            registerGlobeIcons(map);

                            map.addSource('simPoints', {type: 'geojson',
                                                        data: {type: 'FeatureCollection', features: []}});
                            // Split across two layers by the per-point 'symbol'
                            // property — MapLibre has no single layer type that
                            // draws both native circles and SDF icons, so
                            // 'circle' points use the fast circle layer and
                            // every other shape (square/diamond/star/…) goes
                            // through the icon layer (see registerGlobeIcons).
                            map.addLayer({
                                id: 'simPointsLayer', type: 'circle', source: 'simPoints',
                                filter: ['==', ['get', 'symbol'], 'circle'],
                                paint: {
                                    'circle-radius': ['get', 'size'],
                                    'circle-color': ['get', 'color'],
                                    'circle-opacity': ['get', 'opacity'],
                                    'circle-stroke-width': 1,
                                    'circle-stroke-color': '#333'
                                }
                            });
                            map.addLayer({
                                id: 'simPointsIconLayer', type: 'symbol', source: 'simPoints',
                                filter: ['!=', ['get', 'symbol'], 'circle'],
                                layout: {
                                    'icon-image': ['get', 'symbol'],
                                    'icon-size': ['/', ['get', 'size'], 7.5],
                                    'icon-allow-overlap': true
                                },
                                paint: {
                                    'icon-color': ['get', 'color'],
                                    'icon-opacity': ['get', 'opacity']
                                }
                            });
                            // Ring shown here when hovering another panel —
                            // the globe's own half of hover_sync.py's sync.
                            map.addSource('simGlobeHighlight', {type: 'geojson',
                                                                data: {type: 'FeatureCollection', features: []}});
                            map.addLayer({
                                id: 'simGlobeHighlightLayer', type: 'circle', source: 'simGlobeHighlight',
                                paint: {
                                    'circle-radius': 9,
                                    'circle-color': 'rgba(0,0,0,0)',
                                    'circle-stroke-width': 3,
                                    'circle-stroke-color': '#000'
                                }
                            });

                            // Self-highlight set directly here (immediate, no
                            // round trip) — hover_sync.py's own
                            // updateGlobeHighlight sets the SAME layer from
                            // the other direction (hovering PCA/map/time/the
                            // table), reading window._simGlobePointsData. The
                            // popup is local to the globe only — the other
                            // panels' own existing hover tooltip mechanism
                            // (Plotly.Fx.loneHover, minimal "ID: ..." text —
                            // see hover_sync.py) already covers them.
                            var pointLayers = ['simPointsLayer', 'simPointsIconLayer'];
                            map.on('mousemove', pointLayers, function(e) {
                                if (!e.features || !e.features.length) return;
                                var f = e.features[0];
                                var hlSrc = map.getSource('simGlobeHighlight');
                                if (hlSrc) hlSrc.setData({type: 'FeatureCollection', features: [
                                    {type: 'Feature', geometry: f.geometry, properties: {}}
                                ]});
                                hoverPopup.setLngLat(e.lngLat)
                                          .setHTML('<b>ID:</b> ' + f.properties.id)
                                          .addTo(map);
                                if (window._hvUpdate) window._hvUpdate(f.properties.id);
                                map.getCanvas().style.cursor = 'pointer';
                            });
                            map.on('mouseleave', pointLayers, function() {
                                var hlSrc = map.getSource('simGlobeHighlight');
                                if (hlSrc) hlSrc.setData({type: 'FeatureCollection', features: []});
                                hoverPopup.remove();
                                if (window._hvUpdate) window._hvUpdate(null);
                                map.getCanvas().style.cursor = '';
                            });
                            // Single-point selection only — no lasso/box
                            // equivalent on a raw MapLibre layer without a
                            // drawing plugin (see callbacks/globe.py's own
                            // "known gaps" note).
                            map.on('click', pointLayers, function(e) {
                                if (!e.features || !e.features.length) return;
                                var id = e.features[0].properties.id;
                                if (window.dash_clientside && window.dash_clientside.set_props) {
                                    window.dash_clientside.set_props('selection-store', {data: [id]});
                                    window.dash_clientside.set_props('selected-source', {data: 'globe click'});
                                }
                            });
                            // Mirrors the flat map's own relayoutData -> map-
                            // view-store capture (further down this file) so
                            // switching back to Flat picks up wherever the
                            // user last navigated to on the globe, the same
                            // way switching INTO the globe picks up the flat
                            // map's last position (initCenter/initZoom above).
                            map.on('moveend', function() {
                                if (!(window.dash_clientside && window.dash_clientside.set_props)) return;
                                var b = map.getBounds();
                                window.dash_clientside.set_props('map-view-store', {data: {
                                    lon0: b.getWest(), lat0: b.getSouth(),
                                    lon1: b.getEast(), lat1: b.getNorth(),
                                }});
                            });

                            window._simGlobeReady = true;
                            if (pointsData) {
                                map.getSource('simPoints').setData(pointsData);
                                window._simGlobePointsData = pointsData;
                            }
                        });
                    } else {
                        // Becoming visible again after being hidden — MapLibre
                        // sizes itself from the container at creation time, so
                        // a size change picked up while hidden needs this.
                        window._simGlobeMap.resize();
                        applyGlobeOptions(window._simGlobeMap);
                        // Re-centre only on the actual View switch into the
                        // globe (not on every style/relief/points update
                        // while already here) — otherwise this would fight
                        // the user's own in-globe navigation.
                        var ctx = window.dash_clientside.callback_context;
                        var triggeredByView = ctx && ctx.triggered &&
                            ctx.triggered.some(function(t) { return t.prop_id === 'map-view-toggle.value'; });
                        if (triggeredByView) {
                            window._simGlobeMap.jumpTo({center: initCenter, zoom: initZoom});
                        }
                        if (window._simGlobeReady && pointsData) {
                            var src = window._simGlobeMap.getSource('simPoints');
                            if (src) {
                                src.setData(pointsData);
                                window._simGlobePointsData = pointsData;
                            }
                        }
                    }
                } catch (err) { /* ignore */ }
                return NO_UPDATE;
            }
            """,
            Output('globe-dummy', 'data'),
            Input('map-view-toggle', 'value'),
            Input('globe-points-store', 'data'),
            Input('map-style-toggle', 'value'),
            Input('map-relief-toggle', 'value'),
            State('map-view-store', 'data'),
            prevent_initial_call=True,
        )

        # Capture the live map view as a lon/lat bounding box whenever it
        # changes, so it can be re-applied to the other basemap on toggle.
        # Tiles read the true visible bounds from the MapLibre map; geo reads
        # its axis ranges. A bounding box maps cleanly onto both basemaps
        # (geo axis ranges fill the pane; tiles centre + zoom).
        app.clientside_callback(
            """
            function(_relayout) {
                var NO_UPDATE = window.dash_clientside.no_update;
                try {
                    var el = document.getElementById('pca-map-plot');
                    if (!el) return NO_UPDATE;
                    var d = el.data ? el : (el.querySelector && el.querySelector('.js-plotly-plot'));
                    if (!d || !d._fullLayout) return NO_UPDATE;
                    var fl = d._fullLayout;
                    // The live MapLibre instance lives at fullLayout[key].
                    // _subplot.map (key 'map' or 'mapbox', possibly suffixed)
                    // in this Plotly version — NOT at fullLayout[key]._map
                    // (confirmed absent here; hover_sync.py's getMapGL uses
                    // that same ._map lookup, so it may be stale too, but
                    // that's a separate concern from this callback). Getting
                    // this wrong silently skipped getBounds() every time and
                    // fell through to the cruder centre+zoom estimate below.
                    var mapGL = null;
                    var flKeys = Object.keys(fl);
                    for (var fi = 0; fi < flKeys.length; fi++) {
                        var fk = flKeys[fi];
                        if (/^(map|mapbox)\d*$/.test(fk) && fl[fk] && fl[fk]._subplot && fl[fk]._subplot.map) {
                            mapGL = fl[fk]._subplot.map;
                            break;
                        }
                    }
                    if (mapGL && mapGL.getBounds) {
                        // Guard against Plotly's own post-relayout "echo":
                        // moments after THIS relayout settles (the view we're
                        // about to capture as correct), something inside
                        // Plotly/react-plotly.js's map-subplot handling calls
                        // mapGL.fitBounds()+flyTo() back toward the figure's
                        // originally-declared center/zoom (confirmed by
                        // instrumenting mapGL.fitBounds/flyTo directly — it
                        // reproduces even with every reachable copy of that
                        // declared value deleted from _fullLayout.map,
                        // _fullLayout.map._input, div.layout.map and
                        // _fullLayout.map._subplot.viewInitial, so whatever
                        // reads it isn't one of those; not pinned down, but
                        // reliably fixable from the outside). This is exactly
                        // what looks like the zoom "partially resetting" —
                        // often every other wheel tick, since the echo only
                        // fires once per gesture's final 'relayout' (not the
                        // continuous 'relayouting' previews during the
                        // gesture itself). Rather than prevent it, watch for
                        // it: snapshot the just-settled camera now, then
                        // briefly poll and snap straight back to it the
                        // moment it's seen to drift — faster than any visible
                        // flicker, and harmless if nothing drifts.
                        var goodCenter = mapGL.getCenter();
                        var goodZoom = mapGL.getZoom();
                        var checks = 0;
                        var watchdog = setInterval(function() {
                            checks++;
                            if (checks > 10) { clearInterval(watchdog); return; }
                            if (!mapGL || mapGL._removed) { clearInterval(watchdog); return; }
                            var z = mapGL.getZoom();
                            var c = mapGL.getCenter();
                            var drifted = Math.abs(z - goodZoom) > 1e-6 ||
                                Math.abs(c.lng - goodCenter.lng) > 1e-9 ||
                                Math.abs(c.lat - goodCenter.lat) > 1e-9;
                            if (drifted) {
                                mapGL.jumpTo({center: goodCenter, zoom: goodZoom});
                                clearInterval(watchdog);
                            }
                        }, 30);

                        var b = mapGL.getBounds();
                        return {lon0: b.getWest(), lat0: b.getSouth(),
                                lon1: b.getEast(), lat1: b.getNorth()};
                    }
                    if (fl.map && fl.map.center) {  // fallback from centre + zoom
                        var span = 360 / Math.pow(2, fl.map.zoom || 1);
                        return {lon0: fl.map.center.lon - span / 2, lon1: fl.map.center.lon + span / 2,
                                lat0: fl.map.center.lat - span / 4, lat1: fl.map.center.lat + span / 4};
                    }
                    if (fl.geo) {
                        // geo.lonaxis.range/lataxis.range are the DECLARED
                        // (scale=1) extent plots.py set from the data — they
                        // stay fixed at that value and are never updated by
                        // interactive pan/zoom. The live view instead moves
                        // geo.center and geo.projection.scale (every geo
                        // projection type uses this pair internally,
                        // including equirectangular), which _fullLayout
                        // reflects after each interaction — derive the
                        // current visible span from the ORIGINAL range
                        // divided by the current scale, centred on the
                        // current centre, rather than reading the
                        // unchanging declared range directly.
                        var baseLonR = fl.geo.lonaxis && fl.geo.lonaxis.range;
                        var baseLatR = fl.geo.lataxis && fl.geo.lataxis.range;
                        var center = fl.geo.center;
                        var scale = fl.geo.projection && fl.geo.projection.scale;
                        if (baseLonR && baseLatR && center && scale) {
                            var lonSpan = (baseLonR[1] - baseLonR[0]) / scale;
                            var latSpan = (baseLatR[1] - baseLatR[0]) / scale;
                            return {lon0: center.lon - lonSpan / 2, lon1: center.lon + lonSpan / 2,
                                    lat0: center.lat - latSpan / 2, lat1: center.lat + latSpan / 2};
                        }
                        // Fallback (no interaction yet, or scale/centre not
                        // resolved): the declared range as-is.
                        if (baseLonR && baseLatR) {
                            return {lon0: baseLonR[0], lat0: baseLatR[0], lon1: baseLonR[1], lat1: baseLatR[1]};
                        }
                    }
                } catch (err) { /* ignore */ }
                return NO_UPDATE;
            }
            """,
            Output('map-view-store', 'data'),
            Input('pca-map-plot', 'relayoutData'),
            prevent_initial_call=True,
        )

        # Correct the tiles basemap's zoom after a basemap-toggle view-restore.
        # update_map_plot (callbacks/plots.py) sets a center+zoom guess from
        # the preserved bbox, but that guess is `zoom = log2(360 / lonSpan)`
        # with no way to know the pane's actual pixel width — the standard
        # tile-zoom formula also needs that (doubling the pane width needs
        # one more zoom level to show the same span), so the guess is
        # systematically too low (too zoomed out → a visibly larger area)
        # whenever the pane isn't exactly 256px wide, which it never is.
        # MapLibre's own fitBounds already knows its real container size and
        # handles the Mercator-vs-equirectangular distortion correctly, so
        # this re-fits precisely from the same preserved bbox right after
        # Plotly applies the server's rougher guess, rather than trying to
        # improve the guess itself.
        app.clientside_callback(
            """
            function(_fig, mapView) {
                var NO_UPDATE = window.dash_clientside.no_update;
                try {
                    if (!mapView) return NO_UPDATE;
                    var lon0 = mapView.lon0, lat0 = mapView.lat0, lon1 = mapView.lon1, lat1 = mapView.lat1;
                    if ([lon0, lat0, lon1, lat1].some(function(v) { return v == null; })) return NO_UPDATE;
                    // Only when THIS figure update is itself the basemap-toggle
                    // restore update_map_plot just made, flagged explicitly via
                    // map._simRestoredView (set only in that one branch — see
                    // its own comment) — NOT merely because center/zoom are
                    // present, since the cached figure builder's own auto-fit
                    // ALSO always sets both on every ordinary rebuild (group,
                    // aesthetics, selection, legend, ...). Reacting to those too
                    // would re-apply this stale preserved bbox over whatever the
                    // user has since panned/zoomed to — a live view that keeps
                    // getting silently (and only partially, since the preserved
                    // bbox is usually close but not identical) knocked back.
                    var mapLayout = _fig && _fig.layout && _fig.layout.map;
                    if (!mapLayout || !mapLayout._simRestoredView) return NO_UPDATE;

                    var el = document.getElementById('pca-map-plot');
                    if (!el) return NO_UPDATE;
                    var d = el.data ? el : (el.querySelector && el.querySelector('.js-plotly-plot'));
                    if (!d || !d._fullLayout || !d._fullLayout.map || !d._fullLayout.map._subplot) return NO_UPDATE;
                    var mapGL = d._fullLayout.map._subplot.map;
                    if (!mapGL || !mapGL.fitBounds) return NO_UPDATE;
                    mapGL.fitBounds([[lon0, lat0], [lon1, lat1]], {animate: false, padding: 0});
                } catch (err) { /* ignore */ }
                return NO_UPDATE;
            }
            """,
            Output('map-fitbounds-dummy', 'data'),
            Input('pca-map-plot', 'figure'),
            State('map-view-store', 'data'),
            prevent_initial_call=True,
        )

        # Tried and confirmed NOT viable: a continuous MapLibre globe
        # projection for the tiles basemap, by calling setProjection()
        # directly on the live map instance (Plotly's own schema has no
        # declarative option for this — go.layout.Map has no 'projection'
        # property). The bundled MapLibre build does not actually expose
        # setProjection (confirmed interactively: `...​._subplot.map.
        # setProjection` is undefined on the live instance, despite the
        # strings 'setProjection'/'globe' appearing somewhere in plotly.js's
        # own minified bundle — a false lead, not evidence of support). The
        # 'Globe' projection choice (layouts/__init__.py's map-projection-
        # toggle) therefore only ever does anything for the map/none basemap
        # (plots.py's Scattergeo 'orthographic') — selecting it while on
        # tiles leaves tiles on ordinary Mercator, same as 'equirectangular'.

        # Fill the geo pane (scattergeo only). A data range whose aspect
        # differs from the pane makes Plotly centre the map and letterbox.
        # Standard fit-bounds rule: keep the binding axis at the data range and
        # EXTEND the other so the box aspect matches the pane aspect, filling
        # the space while keeping all data visible. Equirectangular maps lon/
        # lat linearly, so that aspect is just lonSpan/latSpan in degrees;
        # Mercator's latitude axis is non-linear (see fillFromBase's own
        # mercY/mercYInv), so the "Mercator projection" checkbox (plots.py's
        # mercator=) needs its own branch below for the same fill to hold.
        #
        # The fill always recomputes from a stored BASE range (the data/preserved
        # range the server rendered) rather than the current — possibly already
        # extended — range, so repeated re-fits cannot drift. A ResizeObserver
        # re-renders Plotly and re-fits whenever the pane changes size (the pane
        # drag-resizers and window-ratio changes do not fire Plotly's own resize).
        app.clientside_callback(
            """
            function(_fig) {
                var NO_UPDATE = window.dash_clientside.no_update;
                try {
                    var el = document.getElementById('pca-map-plot');
                    if (!el) return NO_UPDATE;
                    var d = el.data ? el : (el.querySelector && el.querySelector('.js-plotly-plot'));
                    if (!d) return NO_UPDATE;

                    function geoRange() {
                        var g = d._fullLayout && d._fullLayout.geo;
                        if (!g || !g.lonaxis || !g.lataxis || !g.lonaxis.range || !g.lataxis.range) return null;
                        return {lon: g.lonaxis.range.slice(), lat: g.lataxis.range.slice()};
                    }
                    function fillFromBase() {
                        var base = d.__simBaseRange;
                        if (!base || !d._fullLayout || !d._fullLayout.geo) return;
                        // Orthographic (globe) has no rectangular lon/lat "window"
                        // to fill in the first place (plots.py centres it via
                        // projection.rotation instead, at Plotly's default scale,
                        // showing a full hemisphere) — nothing to do here.
                        if (d._fullLayout.geo.projection &&
                            d._fullLayout.geo.projection.type === 'orthographic') return;
                        var dom = d._fullLayout.geo.domain || {x: [0, 1], y: [0, 1]};
                        // Live container size — dcc.Graph's own autosize does not
                        // catch pane drag-resizes, so we drive the plot size here.
                        var rc = el.getBoundingClientRect();
                        var pxW = rc.width * (dom.x[1] - dom.x[0]);
                        var pxH = rc.height * (dom.y[1] - dom.y[0]);
                        if (!pxW || !pxH) return;
                        var paneAspect = pxW / pxH;

                        // Centre a span of width `span` on `mid`, but keep it inside
                        // [-lim, lim]: if it would overflow one edge (e.g. past the
                        // north pole), shift it the other way so the extra space
                        // shows real land rather than blank beyond-pole ocean.
                        function fit(mid, span, lim) {
                            if (span >= 2 * lim) return [-lim, lim];
                            var lo = mid - span / 2, hi = mid + span / 2;
                            if (hi > lim) { lo -= (hi - lim); hi = lim; }
                            if (lo < -lim) { hi += (-lim - lo); lo = -lim; }
                            return [lo, hi];
                        }

                        var lonSpan = base.lon[1] - base.lon[0];
                        var newLon = base.lon.slice(), newLat = base.lat.slice();
                        var isMercator = d._fullLayout.geo.projection &&
                                          d._fullLayout.geo.projection.type === 'mercator';

                        if (isMercator) {
                            // Mercator maps longitude degrees linearly but latitude
                            // through y = ln(tan(pi/4 + lat/2)) ("mercY") — the box
                            // aspect has to be compared/extended in that space (both
                            // ends up in radians), not in raw latitude degrees, or
                            // the fill would be increasingly wrong further from the
                            // equator (equirectangular needs none of this since it
                            // maps both axes linearly in the same degree units).
                            function mercY(latDeg) {
                                return Math.log(Math.tan(Math.PI / 4 + (latDeg * Math.PI / 180) / 2));
                            }
                            function mercYInv(y) {
                                return (2 * Math.atan(Math.exp(y)) - Math.PI / 2) * 180 / Math.PI;
                            }
                            var lonSpanRad = lonSpan * Math.PI / 180;
                            var y0 = mercY(base.lat[0]), y1 = mercY(base.lat[1]);
                            var ySpan = y1 - y0;
                            if (lonSpanRad <= 0 || ySpan <= 0) return;
                            // Standard Web Mercator latitude cutoff (~85.0511deg),
                            // where y = pi — beyond it the projection diverges.
                            var yLimit = mercY(85.05112878);
                            if (lonSpanRad / ySpan < paneAspect) {
                                // Latitude binds → keep base latitude, extend longitude.
                                newLon = fit((base.lon[0] + base.lon[1]) / 2,
                                             (ySpan * paneAspect) * 180 / Math.PI, 180);
                            } else {
                                // Longitude binds → keep base longitude, extend
                                // latitude in y-space, then convert back to degrees.
                                var fittedY = fit((y0 + y1) / 2, lonSpanRad / paneAspect, yLimit);
                                newLat = [mercYInv(fittedY[0]), mercYInv(fittedY[1])];
                            }
                        } else {
                            // Equirectangular: box aspect is lonSpan/latSpan in degrees.
                            var latSpan = base.lat[1] - base.lat[0];
                            if (lonSpan <= 0 || latSpan <= 0) return;
                            if (lonSpan / latSpan < paneAspect) {
                                // Latitude binds → keep base latitude, extend longitude.
                                newLon = fit((base.lon[0] + base.lon[1]) / 2, latSpan * paneAspect, 180);
                            } else {
                                // Longitude binds → keep base longitude, extend latitude.
                                newLat = fit((base.lat[0] + base.lat[1]) / 2, lonSpan / paneAspect, 90);
                            }
                        }

                        // Skip if nothing changed (avoids churn; no resize loop
                        // since setting the plot size does not change the container).
                        var cur = geoRange();
                        var fl = d._fullLayout;
                        if (cur &&
                            Math.abs(cur.lon[0] - newLon[0]) < 0.05 && Math.abs(cur.lon[1] - newLon[1]) < 0.05 &&
                            Math.abs(cur.lat[0] - newLat[0]) < 0.05 && Math.abs(cur.lat[1] - newLat[1]) < 0.05 &&
                            Math.abs((fl.width || 0) - rc.width) < 1 && Math.abs((fl.height || 0) - rc.height) < 1) return;
                        Plotly.relayout(d, {
                            width: rc.width, height: rc.height,
                            'geo.lonaxis.range': newLon, 'geo.lataxis.range': newLat
                        });
                    }

                    if (!d._fullLayout || !d._fullLayout.geo) return NO_UPDATE;

                    // A figure update means the server rendered a fresh data/
                    // preserved range: adopt it as the base to fill from.
                    var r = geoRange();
                    if (r) d.__simBaseRange = r;

                    // Re-fit on any container resize (pane drag-resizers, window
                    // ratio changes) — these do not fire dcc.Graph's autosize.
                    if (!d.__simResizeObs && window.ResizeObserver) {
                        d.__simResizeObs = new ResizeObserver(function() {
                            window.requestAnimationFrame(fillFromBase);
                        });
                        d.__simResizeObs.observe(el);
                    }

                    fillFromBase();
                } catch (err) { /* ignore */ }
                return NO_UPDATE;
            }
            """,
            Output('map-fill-dummy', 'data'),
            Input('pca-map-plot', 'figure'),
            prevent_initial_call=True,
        )

    # Right-panel tab switching (Table / Details / Filter)
    app.clientside_callback(
        """
        function(active_tab) {
            var map = {
                'tab-table':   'right-tab-table-content',
                'tab-details': 'right-tab-details-content',
                'tab-filter':  'right-tab-filter-content'
            };
            Object.keys(map).forEach(function(tab) {
                var el = document.getElementById(map[tab]);
                if (!el) return;
                var isActive = (tab === active_tab);
                el.style.display = isActive
                    ? (tab === 'tab-filter' ? 'flex' : tab === 'tab-table' ? 'flex' : 'block')
                    : 'none';
            });
            return window.dash_clientside.no_update;
        }
        """,
        Output('right-panel-tabs-dummy', 'data'),
        Input('right-panel-tabs', 'value'),
        prevent_initial_call='initial_duplicate'
    )

    # File-loader callbacks (eigenvec / annotation loaders + Settings). Shown as
    # tab content wherever data is missing; each Load relaunches the process.
    register_setup_callbacks(
        app, args,
        show_eigenvec_loader=df is None,
        show_annotation_loader=annotation_desc is None,
        show_embedded_annotation_button=(has_embedded_annotation_cols or df is None),
    )

    # Data-dependent callbacks need the DataFrame; skip them until data is loaded.
    if df is not None:
        # Register hover update callbacks (factory pattern)
        register_hover_update_callbacks(
            app,
            args,
            df,
            annotation_desc,
            show_map_plot=show_map_plot,
            show_time_plot=show_time_plot,
            show_annotation_table=show_annotation_table,
        )

        # Register all application callbacks
        register_all_callbacks(
            app, args, df, pcs, annotation_desc,
            ANNOTATION_TIME, ANNOTATION_LAT, ANNOTATION_LONG
        )

    logging.info("Dash application created successfully")
    return app
