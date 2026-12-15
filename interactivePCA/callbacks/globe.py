"""
Globe (3D) view: a standalone MapLibre GL instance rendered outside Plotly's
figure system entirely — not a dcc.Graph at all (see layouts/__init__.py's
'pca-globe-plot' div). Plotly's own bundled MapLibre build has neither globe
projection nor terrain support (confirmed interactively:
`...​._subplot.map.setProjection` is undefined on the live instance it
creates) — so this view loads a fresh MapLibre GL JS build from a CDN
instead (app.py's Dash() constructor) and drives it directly via a
clientside callback (app.py:register_globe_callbacks), bridging
hover/selection back into the app's existing sync — hover via the same
window._hvUpdate hook every other panel's hover already uses
(callbacks/hover_sync.py), selection via dash_clientside.set_props onto
selection-store directly, since a raw MapLibre click handler cannot return
through a normal Dash callback's Output.

This module only prepares the DATA (a GeoJSON FeatureCollection, one point
feature per sample) as a dcc.Store — a Python callback cannot call a JS
library's methods directly, so the actual map/terrain/points rendering is
entirely clientside.

Known gaps (not attempted — this is already a large feature on its own):
- No lasso/box selection — only single-point click selection.
- The preserved-view-across-toggle feature (map-view-store, app.py's
  fitBounds correction) does not extend to this view.
"""

import plotly.colors as pc
from dash import Input, Output, no_update

from ..components import get_aesthetics_for_group, get_symbol_map_for_group
from ..symbols import MAP_SYMBOLS
from .selection import EMPTY_SELECTION


def register_globe_callbacks(app, args, df, ANNOTATION_LAT, ANNOTATION_LONG, show_map_plot=True):
    """Register the Globe (3D) view's point-data callback.

    The clientside half (map/terrain init, point rendering, hover/click
    wiring) lives in app.py, registered unconditionally there (it only ever
    does anything once the View dropdown is actually switched to 'globe3d',
    which cannot happen unless show_map_plot is true in the first place —
    the dropdown option only exists then).
    """
    if not show_map_plot:
        return

    @app.callback(
        Output('globe-points-store', 'data'),
        Input('dropdown-group', 'value'),
        Input('marker-aesthetics-store', 'data'),
        Input('dropdown-map-x', 'value'),
        Input('dropdown-map-y', 'value'),
        Input('selection-store', 'data'),
        Input('map-view-toggle', 'value'),
        Input('dropdown-group-symbol', 'value'),
        Input('symbol-aesthetics-store', 'data'),
        prevent_initial_call=False,
    )
    def update_globe_points(group, aesthetics_store, lon_col, lat_col, selection_store, map_view,
                             group_symbol, symbol_store):
        # Only the active view needs this rebuilt — skip the (non-trivial,
        # whole-dataframe) work otherwise, same reasoning as update_map_plot's
        # own early return for the flat view (callbacks/plots.py).
        if map_view != 'globe3d':
            return no_update

        lon_col = lon_col or ANNOTATION_LONG
        lat_col = lat_col or ANNOTATION_LAT
        if not lon_col or not lat_col or lon_col not in df.columns or lat_col not in df.columns:
            return {'type': 'FeatureCollection', 'features': []}

        aesthetics = get_aesthetics_for_group(args, group, df, aesthetics_store)
        color_map = aesthetics.get('color', {})
        default_color = color_map.get('default', '#1f77b4')
        unselected_color = color_map.get('unselected', default_color)
        opacity_map = aesthetics.get('opacity', {})
        default_opacity = opacity_map.get('default', 0.9)
        unselected_opacity = opacity_map.get('unselected', 0.3)
        size_map = aesthetics.get('size', {})
        default_size = size_map.get('default', 6)
        unselected_size = size_map.get('unselected', default_size)
        # Mirrors get_marker_dict(mapplot=True): the map (and so the globe)
        # uses the 'symbol_map' vocabulary (MAP_SYMBOLS-restricted), falling
        # back to 'symbol' for stores saved before that field existed.
        symbol_map = aesthetics.get('symbol_map', aesthetics.get('symbol', {}))
        default_symbol = symbol_map.get('default', 'circle')
        is_categorical = (
            group != 'none' and group in df.columns and df[group].dtype.kind not in 'fi'
        )
        is_continuous = (
            group != 'none' and group in df.columns and df[group].dtype.kind in 'fi'
        )

        # Second ("Shape") grouping dropdown — when set, overrides the symbol
        # for every point regardless of the colour grouping, same as the
        # tiles basemap's dual mode (plots.py:_generate_map_fig_scattermap_cached).
        gs = group_symbol if group_symbol and group_symbol != 'none' else None
        sym_aest = get_symbol_map_for_group(gs, df, symbol_store) if gs else {}
        dual_symbol = bool(gs and gs in df.columns and sym_aest)

        # Same selection-store conventions used everywhere else: missing/empty
        # means "no filter, everything selected"; EMPTY_SELECTION is the
        # sentinel for "genuinely nothing selected" (as opposed to "no filter
        # applied yet") — see callbacks/selection.py's own definition.
        if not selection_store:
            selected_set = None
        elif selection_store == EMPTY_SELECTION:
            selected_set = set()
        else:
            selected_set = set(str(sid) for sid in selection_store)

        df_map = df.dropna(subset=[lat_col, lon_col])

        # Continuous Color-by: sample the same named colorscale the other
        # three plots use (aesthetics['color']['colorscale'], e.g. Viridis)
        # at each point's normalized value, all at once (sample_colorscale
        # takes a whole list) — MapLibre's circle-color paint property then
        # just reads this pre-computed per-point colour like it already does
        # for the categorical case, no client-side colour-scale logic needed.
        point_colors = None
        if is_continuous:
            values = df_map[group].astype(float)
            vmin, vmax = values.min(), values.max()
            span = (vmax - vmin) or 1.0
            normalized = ((values - vmin) / span).clip(0, 1).fillna(0.5).tolist()
            colorscale_name = color_map.get('colorscale', 'Viridis')
            try:
                point_colors = pc.sample_colorscale(colorscale_name, normalized, colortype='rgb')
            except Exception:  # noqa: BLE001 — unrecognised colorscale name, fall back to flat colour
                point_colors = None

        features = []
        for i, (_, row) in enumerate(df_map.iterrows()):
            sid = str(row['id'])
            group_key = str(row[group]) if is_categorical else 'default'
            selected = selected_set is None or sid in selected_set

            # Colour: categorical/continuous per-point value when selected,
            # the single 'unselected' colour when not — matching
            # get_marker_dict(mapplot=True)'s unselected branch, which swaps
            # the colour itself (not just its opacity).
            if not selected:
                color = unselected_color
            elif is_categorical:
                color = color_map.get(group_key, default_color)
            elif point_colors is not None:
                color = point_colors[i]
            else:
                color = default_color

            opacity = (opacity_map.get(group_key, default_opacity)
                       if selected else unselected_opacity)
            size = size_map.get(group_key, default_size) if selected else unselected_size

            # Symbol never changes with selection state (get_marker_dict's
            # unselected marker dict never sets it either) — only the dual
            # shape-group override, when active, takes priority over the
            # colour group's own per-category symbol.
            if dual_symbol:
                symbol = sym_aest.get(str(row[gs]), sym_aest.get('default', 'circle'))
            else:
                symbol = symbol_map.get(group_key, default_symbol)
            if symbol not in MAP_SYMBOLS:
                symbol = 'circle'

            features.append({
                'type': 'Feature',
                'geometry': {'type': 'Point', 'coordinates': [float(row[lon_col]), float(row[lat_col])]},
                'properties': {
                    'id': sid, 'color': color, 'opacity': opacity,
                    'size': float(size), 'symbol': symbol,
                },
            })
        return {'type': 'FeatureCollection', 'features': features}
