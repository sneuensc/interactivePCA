"""
Plotting functions for PCA visualization.
"""

import logging
import numpy as np
import pandas as pd
import plotly.graph_objects as go
from functools import lru_cache
from .utils import dict_of_dicts_to_tuple, tuple_to_dict_of_dicts


# Global DataFrame - set once at app initialization
_df = None

# Ocean colour for the Scattergeo basemap; also used as the figure background
# so the conformal-projection letterbox margins read as sea (see below).
_MAP_OCEAN_COLOR = 'rgb(220, 235, 250)'


def _to_rgba(color: str, opacity: float) -> str:
    """Return an rgba() string that encodes *opacity* into *color*.

    Handles #rrggbb, #rgb, and named CSS colours that happen to be hex-safe.
    Falls back to the original colour string on parse failure.
    """
    try:
        c = color.strip().lstrip('#')
        if len(c) == 3:
            c = c[0]*2 + c[1]*2 + c[2]*2
        if len(c) == 6:
            r, g, b = int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
            return f'rgba({r},{g},{b},{opacity})'
    except (ValueError, AttributeError):
        pass
    return color


def set_dataframe(df):
    """
    Set the global DataFrame for plotting functions.
    Call this once after loading data in create_app().

    Clears the figure-builder caches below: their keys (column/aesthetics
    arguments) don't include _df itself, so without this, calling
    create_app() more than once in the same process (as the test suite does)
    could return a figure built from a *previous* dataset whenever the cache
    keys happened to collide.

    Args:
        df: DataFrame with PCA and annotation data
    """
    global _df
    _df = df
    _generate_fig_scatter2d_cached.cache_clear()
    _generate_fig_scatter3d_cached.cache_clear()
    _generate_map_fig_scattermap_cached.cache_clear()
    _generate_map_fig_scattergeo_cached.cache_clear()


def get_selected_df_both(selected_ids):
    """Get both selected and unselected DataFrames."""
    if not selected_ids:
        return _df, _df.iloc[0:0]
    selected_mask = np.isin(_df['id'], selected_ids)
    return _df[selected_mask], _df[~selected_mask]


_SCATTER3D_SYMBOL_MAP = {
    'triangle-up':   'circle',
    'triangle-down': 'square',
    'star':          'diamond',
}

def _to_3d_symbol(sym):
    """Map a 2D Plotly symbol name to the nearest valid Scatter3d symbol."""
    if isinstance(sym, (list, tuple, np.ndarray)):
        return [_SCATTER3D_SYMBOL_MAP.get(s, s) for s in sym]
    return _SCATTER3D_SYMBOL_MAP.get(sym, sym)


def build_symbol_legend_traces(group_symbol, symbol_aest, default_size=8, trace_type='scatter'):
    """Return empty marker traces forming the shape-group legend section.

    All entries share legendgroup='grp_shape' and the first carries a legend
    group title, so they render as a titled block inside the single main legend
    (below the colour-group block). Colours are neutral grey — this legend
    encodes shape only.
    """
    entries = [(k, v) for k, v in symbol_aest.items() if k != 'default']
    result = []
    for i, (sym_val, sym_name) in enumerate(entries):
        trace = {
            'type': trace_type, 'mode': 'markers',
            'marker': {'size': default_size, 'color': '#888888', 'symbol': sym_name},
            'name': str(sym_val),
            'legendgroup': 'grp_shape',
            'showlegend': True, 'hovertemplate': '<extra></extra>',
        }
        if i == 0:
            trace['legendgrouptitle'] = {'text': group_symbol}
        if trace_type == 'scatter3d':
            trace['x'] = [None]; trace['y'] = [None]; trace['z'] = [None]
        else:
            trace['x'] = [None]; trace['y'] = [None]
        result.append(trace)
    return result


def _ordered_group_iter(df, group, aesthetics_group):
    """Return (g, group_df) pairs in plotting order (Order 1 = last drawn = on top).

    Groups not listed in aesthetics['order'] are placed first (bottom layer).
    """
    pairs = list(df.groupby(group, sort=False))
    order = aesthetics_group.get('order')
    if order:
        # Reverse the order list so that index 0 (Order 1) maps to the highest
        # sort key and is therefore appended last → drawn last → on top.
        reversed_order = list(reversed(order))
        order_map = {v: i for i, v in enumerate(reversed_order)}
        # Unlisted groups get -1 → sort before everything → drawn first (bottom)
        pairs.sort(key=lambda pair: order_map.get(str(pair[0]), -1))
    return pairs


def get_marker_dict(group, aesthetics_group, df_subset=None, legend=True, continuous=False, unselected=False, mapplot=False):
    """
    Build a Plotly marker dict for different cases (categorical, continuous, unselected).
    
    Args:
        group: Group name
        aesthetics_group: Dictionary with aesthetic settings
        df_subset: Specific DataFrame subset (for continuous colors with filtered data)
        legend: Whether to show legend
        continuous: Whether the variable is continuous
        unselected: Whether these are unselected points
        mapplot: Whether this is for a map plot
    
    Returns:
        Dictionary with marker settings
    """
    point_color = aesthetics_group['color']
    point_size = aesthetics_group['size']
    point_opacity = aesthetics_group['opacity']
    # symbol_map may be absent in stores created before this feature was added
    # (e.g. an older saved --session/--aesthetics-file); fall back to the plain
    # symbol map so the map still renders instead of raising a KeyError.
    point_symbol = aesthetics_group['symbol'] if not mapplot else aesthetics_group.get('symbol_map', aesthetics_group['symbol'])
    # line_color may be absent in stores created before this feature was added;
    # fall back to fill colour so the map/scatter render correctly regardless.
    line_color_map = aesthetics_group.get('line_color')
    if line_color_map is None:
        line_color_map = point_color   # fill colour as default border

    if group == 'none':
        group = 'default'
    else:
        # Convert to string for consistent dictionary lookup
        group = str(group)

    # Unselected case
    if unselected:
        unsel_color   = point_color.get('unselected', point_color.get('default', '#cccccc'))
        unsel_opacity = point_opacity.get('unselected', point_opacity.get('default', 0.3))
        unsel_size    = point_size.get('unselected', point_size.get('default', 6))
        if mapplot:
            # Scattermap ignores unselected.marker.opacity — bake opacity into
            # the colour as an RGBA string so it is always respected.
            marker = dict(size=unsel_size, color=_to_rgba(unsel_color, unsel_opacity))
        else:
            marker = dict(size=unsel_size, color=unsel_color, opacity=unsel_opacity)
        lc = None   # unselected.marker never accepts 'line' (see below)
    # Continuous color scale
    elif continuous:
        # Use provided subset or global df
        df = df_subset if df_subset is not None else _df
        marker = dict(
            size=point_size.get(group, point_size['default']),
            opacity=point_opacity.get(group, point_opacity['default']),
            symbol=point_symbol.get(group, point_symbol['default']),
            color=df[group],  # numeric values needed for continuous coloring
            colorscale=point_color['colorscale'],
            colorbar=dict(title=group) if legend else None,
            showscale=legend
        )
        lc = line_color_map.get(group, line_color_map.get('default'))
    # Categorical color
    else:
        marker = dict(
            size=point_size.get(group, point_size['default']),
            opacity=point_opacity.get(group, point_opacity['default']),
            symbol=point_symbol.get(group, point_symbol['default']),
            color=point_color.get(group, point_color.get('default'))
        )
        lc = line_color_map.get(group, line_color_map.get('default'))

    # unselected.marker and Scattermap.Marker do not accept 'line'
    if lc and not unselected and not mapplot:
        marker['line'] = dict(color=lc, width=1)

    return marker


@lru_cache(maxsize=32)
def _generate_fig_scatter2d_cached(x_col, y_col, group, aesthetics_tuple, legend=True, xlab=True, ylab=True,
                           group_symbol=None, symbol_aest_tuple=None):
    """Generate 2D scatter plot (cached). group_symbol overrides per-point symbols."""
    aesthetics_group = tuple_to_dict_of_dicts(aesthetics_tuple)
    symbol_aest = tuple_to_dict_of_dicts(symbol_aest_tuple) if symbol_aest_tuple else {}
    dual = bool(group_symbol and group_symbol != 'none' and
                group_symbol in _df.columns and symbol_aest)

    def _mk(g, df_sub):
        """Build marker dict, optionally applying per-point symbol overrides."""
        m = dict(get_marker_dict(g, aesthetics_group))
        if dual:
            m['symbol'] = [symbol_aest.get(str(v), symbol_aest.get('default', 'circle'))
                           for v in df_sub[group_symbol]]
        return m

    traces = []

    # Use WebGL for large datasets for better performance
    use_gl = len(_df) > 3000
    scatter_trace = go.Scattergl if use_gl else go.Scatter

    if group == 'none':
        traces.append(scatter_trace(
            x=_df[x_col],
            y=_df[y_col],
            mode='markers',
            marker=_mk('none', _df),
            unselected=dict(marker=get_marker_dict(group, aesthetics_group, unselected=True)),
            name=str(group),
            customdata=_df['id'],
            text=group,
            hovertemplate="<b>ID:</b> %{customdata}<br><extra></extra>",
            showlegend=legend
        ))
    elif _df[group].dtype.kind in 'fi':
        # Continuous variable
        m = dict(get_marker_dict(group, aesthetics_group, df_subset=_df, legend=legend, continuous=True))
        if dual:
            m['symbol'] = [symbol_aest.get(str(v), symbol_aest.get('default', 'circle'))
                           for v in _df[group_symbol]]
        traces.append(scatter_trace(
            x=_df[x_col],
            y=_df[y_col],
            mode='markers',
            marker=m,
            unselected=dict(marker=get_marker_dict(group, aesthetics_group, unselected=True)),
            name=group,
            customdata=_df['id'],
            text=_df[group],
            hovertemplate="<b>Group:</b> %{text}<br><b>ID:</b> %{customdata}<br><extra></extra>",
            showlegend=False
        ))
    else:
        # Categorical
        for g, group_df in _ordered_group_iter(_df, group, aesthetics_group):
            traces.append(scatter_trace(
                x=group_df[x_col],
                y=group_df[y_col],
                mode='markers',
                marker=_mk(g, group_df),
                unselected=dict(marker=get_marker_dict(g, aesthetics_group, unselected=True)),
                name=str(g),
                customdata=group_df['id'],
                text=group_df[group],
                hovertemplate="<b>Group:</b> %{text}<br><b>ID:</b> %{customdata}<br><extra></extra>",
                showlegend=legend
            ))

    traces.append(scatter_trace(
        x=[], y=[],
        mode='markers',
        marker=dict(
            size=16,
            color='rgba(0,0,0,0)',
            symbol='circle-open',
            line=dict(width=2.5, color='black')
        ),
        name='__hover_highlight__',
        showlegend=False,
        hovertemplate='<extra></extra>'
    ))

    fig = go.Figure(traces)
    fig.update_layout(
        xaxis_title=x_col if xlab else '',
        yaxis_title=y_col if ylab else '',
    )
    return fig


def generate_fig_scatter2d(*args, **kwargs):
    """Public entry point for the cached 2D scatter builder.

    Returns a fresh copy of the cached figure on every call (including cache
    hits) — callers (layouts/__init__.py, callbacks/plots.py) call
    .update_layout() on what they get back, and mutating the object held in
    the lru_cache directly would leak layout changes from one caller into
    every other caller that later gets the same cache hit.
    """
    return go.Figure(_generate_fig_scatter2d_cached(*args, **kwargs))


@lru_cache(maxsize=32)
def _generate_fig_scatter3d_cached(x_col, y_col, z_col, group, aesthetics_tuple, legend=True,
                          xlab=True, ylab=True, zlab=True, selected_ids_tuple=None,
                          group_symbol=None, symbol_aest_tuple=None):
    """Generate 3D scatter plot (cached). group_symbol overrides per-point symbols."""
    aesthetics_group = tuple_to_dict_of_dicts(aesthetics_tuple)
    symbol_aest = tuple_to_dict_of_dicts(symbol_aest_tuple) if symbol_aest_tuple else {}
    selected_ids = list(selected_ids_tuple) if selected_ids_tuple else []
    dual = bool(group_symbol and group_symbol != 'none' and
                group_symbol in _df.columns and symbol_aest)

    def _mk(g, df_sub):
        m = dict(get_marker_dict(g, aesthetics_group))
        if dual:
            m['symbol'] = _to_3d_symbol(
                [symbol_aest.get(str(v), symbol_aest.get('default', 'circle'))
                 for v in df_sub[group_symbol]]
            )
        else:
            m['symbol'] = _to_3d_symbol(m.get('symbol', 'circle'))
        return m

    traces = []

    # Split into selected and unselected
    df_selected, df_unselected = get_selected_df_both(selected_ids)

    if not df_unselected.empty:
        traces.append(go.Scatter3d(
            x=df_unselected[x_col],
            y=df_unselected[y_col],
            z=df_unselected[z_col],
            mode='markers',
            marker=get_marker_dict(group, aesthetics_group, unselected=True),
            name='Unselected',
            customdata=df_unselected['id'],
            showlegend=False,
            hoverinfo='skip'
        ))

    if group == 'none':
        traces.append(go.Scatter3d(
            x=df_selected[x_col],
            y=df_selected[y_col],
            z=df_selected[z_col],
            mode='markers',
            marker=_mk('none', df_selected),
            name=str(group),
            customdata=df_selected['id'],
            text=group,
            showlegend=legend
        ))
    elif _df[group].dtype.kind in 'fi':
        m = dict(get_marker_dict(group, aesthetics_group, df_subset=df_selected, legend=legend, continuous=True))
        if dual:
            m['symbol'] = [symbol_aest.get(str(v), symbol_aest.get('default', 'circle'))
                           for v in df_selected[group_symbol]]
        traces.append(go.Scatter3d(
            x=df_selected[x_col],
            y=df_selected[y_col],
            z=df_selected[z_col],
            mode='markers',
            marker=m,
            name=group,
            customdata=df_selected['id'],
            text=df_selected[group],
            showlegend=False
        ))
    else:
        for g, group_df in _ordered_group_iter(df_selected, group, aesthetics_group):
            if group_df.empty:
                continue
            traces.append(go.Scatter3d(
                x=group_df[x_col],
                y=group_df[y_col],
                z=group_df[z_col],
                mode='markers',
                marker=_mk(g, group_df),
                name=str(g),
                customdata=group_df['id'],
                text=group_df[group],
                showlegend=legend
            ))

    traces.append(go.Scatter3d(
        x=[], y=[], z=[],
        mode='markers',
        marker=dict(size=10, color='rgba(0,0,0,0)', line=dict(width=3, color='black')),
        name='__hover_highlight__',
        showlegend=False,
        hovertemplate='<extra></extra>'
    ))

    fig = go.Figure(traces)
    fig.update_layout(
        scene=dict(
            xaxis_title=x_col if xlab else '',
            yaxis_title=y_col if ylab else '',
            zaxis_title=z_col if zlab else ''
        ),
        legend=dict(title=group)
    )
    return fig


def generate_fig_scatter3d(*args, **kwargs):
    """Public entry point for the cached 3D scatter builder — see
    generate_fig_scatter2d's docstring for why this returns a copy."""
    return go.Figure(_generate_fig_scatter3d_cached(*args, **kwargs))


@lru_cache(maxsize=32)
def _generate_map_fig_scattermap_cached(group, aesthetics_tuple, legend=True, lat_col=None, lon_col=None,
                                group_symbol=None, symbol_aest_tuple=None):
    """
    Generate map figure using Scattermap (cached for performance).
    
    Args:
        group: Grouping variable
        aesthetics_tuple: Tuple representation of aesthetics (for caching)
        legend: Whether to show legend
        lat_col: Latitude column name
        lon_col: Longitude column name
    
    Returns:
        Plotly Figure object
        
    Note:
        Uses global _df DataFrame.
    """
    aesthetics_group = tuple_to_dict_of_dicts(aesthetics_tuple)
    sym_aest = tuple_to_dict_of_dicts(symbol_aest_tuple) if symbol_aest_tuple else {}
    # Shape grouping IS applied on the map: 'circle' renders natively and every
    # other symbol is drawn from a generated SDF icon (see the styleimagemissing
    # handler in app.py) so it is tinted by the group colour. Symbols outside
    # MAP_SYMBOLS fall back to a circle.
    dual = bool(group_symbol and group_symbol != 'none'
                and group_symbol in _df.columns and sym_aest)

    def _mk_map(g, df_sub):
        m = dict(get_marker_dict(g, aesthetics_group, df_subset=df_map, mapplot=True))
        if dual:
            m['symbol'] = [sym_aest.get(str(v), sym_aest.get('default', 'circle'))
                           for v in df_sub[group_symbol]]
        return m

    traces = []

    if lat_col is None or lon_col is None or lat_col not in _df.columns or lon_col not in _df.columns:
        # Return empty figure if coordinates not available
        return go.Figure().add_annotation(
            text="Geographic coordinates not available",
            showarrow=False,
            font={'size': 20}
        )

    # Remove rows with missing coordinates
    df_map = _df.dropna(subset=[lat_col, lon_col])

    if df_map.empty:
        return go.Figure().add_annotation(
            text="No valid geographic coordinates found",
            showarrow=False,
            font={'size': 20}
        )

    if group == 'none':
        traces.append(go.Scattermap(
            lat=df_map[lat_col],
            lon=df_map[lon_col],
            mode='markers',
            marker=_mk_map('none', df_map),
            unselected=dict(marker=get_marker_dict(group, aesthetics_group, unselected=True, mapplot=True)),
            name=group,
            customdata=df_map['id'],
            text=str(group),
            showlegend=legend,
        ))
    elif df_map[group].dtype.kind in 'fi':
        _cont_mk = dict(get_marker_dict(group, aesthetics_group, df_subset=df_map, legend=legend, continuous=True, mapplot=True))
        # Emit the colour array as a plain list. Serialised as a Plotly binary
        # typed-array (the default for numpy), Scattermap fails to render the
        # continuous colour layer and the map shows no points.
        if 'color' in _cont_mk and hasattr(_cont_mk['color'], 'tolist'):
            _cont_mk['color'] = _cont_mk['color'].tolist()
        # Shape is deliberately NOT applied here: map SDF icons are tinted by a
        # single icon-color and cannot carry a continuous colour scale, so a
        # continuous colour grouping always uses circles on the map.
        traces.append(go.Scattermap(
            lat=df_map[lat_col],
            lon=df_map[lon_col],
            mode='markers',
            marker=_cont_mk,
            unselected=dict(marker=get_marker_dict(group, aesthetics_group, unselected=True, mapplot=True)),
            name=group,
            customdata=df_map['id'],
            text=df_map[group],
            # A colorbar (set via get_marker_dict's showscale above) already
            # serves as the "legend" for a continuous scale, matching the
            # 2D/3D scatter plots — a trace legend entry here would be redundant.
            showlegend=False,
        ))
    else:
        for g, group_df in _ordered_group_iter(df_map, group, aesthetics_group):
            if group_df.empty:
                continue
            traces.append(go.Scattermap(
                lat=group_df[lat_col],
                lon=group_df[lon_col],
                mode='markers',
                marker=_mk_map(g, group_df),
                unselected=dict(marker=get_marker_dict(g, aesthetics_group, unselected=True, mapplot=True)),
                name=str(g),
                customdata=group_df['id'],
                text=group_df[group],
                showlegend=legend,
            ))

    traces.append(go.Scattermap(
        lat=[], lon=[],
        mode='markers',
        marker=dict(size=20, color='black', opacity=0.4),
        name='__hover_highlight__',
        showlegend=False,
        hovertemplate='<extra></extra>'
    ))

    fig = go.Figure(traces)

    # Auto-zoom/center to data bounds.
    # Mercator correction: 1 degree of latitude ≈ 1/cos(lat) degrees of
    # longitude on screen, so we normalise the lat range before picking zoom.
    import math as _math
    lats = df_map[lat_col].dropna()
    lons = df_map[lon_col].dropna()
    if not lats.empty:
        center_lat = float(lats.mean())
        center_lon = float(lons.mean())
        lat_range = max(float(lats.max() - lats.min()), 0.01)
        lon_range = max(float(lons.max() - lons.min()), 0.01)
        lat_factor = max(abs(_math.cos(_math.radians(center_lat))), 0.01)
        max_range = max(lon_range, lat_range / lat_factor)
        zoom = max(1, min(13, round(_math.log2(360 / max_range))))
        fig.update_layout(map=dict(center=dict(lat=center_lat, lon=center_lon), zoom=zoom))

    return fig


def generate_map_fig_scattermap(*args, **kwargs):
    """Public entry point for the cached Scattermap builder — see
    generate_fig_scatter2d's docstring for why this returns a copy."""
    return go.Figure(_generate_map_fig_scattermap_cached(*args, **kwargs))


# create_geographical_map is the name actually used by every call site
# (callbacks/plots.py, layouts/__init__.py) — kept as the primary public name
# rather than an alias, so there is exactly one obvious way to call it.
create_geographical_map = generate_map_fig_scattermap


@lru_cache(maxsize=32)
def _generate_map_fig_scattergeo_cached(group, aesthetics_tuple, legend=True, lat_col=None, lon_col=None,
                                group_symbol=None, symbol_aest_tuple=None, blank=False):
    """Geographic map using Scattergeo (SVG "geo" subplot, cached).

    Scattergeo shares the 2D scatter's marker semantics — native symbols,
    marker borders, per-point colour scales, and selected/unselected styling —
    so it stays visually consistent with the PCA and time plots. The trade-off
    versus Scattermap is a projected vector basemap (coastlines/countries)
    instead of interactive raster/vector map tiles.

    blank=True switches off every basemap layer (land/ocean/coastlines/
    countries) — the "None" background option, for plotting just the points
    with no geography drawn underneath.

    Always Mercator — there is no live Projection control any more (it was
    removed as a redundant third way to pick a map style/shape, on top of
    Style and View) — matching the Scattermap/MapLibre raster styles' own
    projection, so switching Style between Outline and Street/Satellite/
    Physical doesn't also change the basemap's distortion. A real rotatable
    3D globe is a separate View (callbacks/globe.py), not a Scattergeo
    projection trick. The pane-fill logic (app.py) that extends one axis to
    fill the pane without letterboxing relies on this always being Mercator
    (it maps latitude degrees non-linearly, unlike the equirectangular case
    it used to also have to handle).

    Uses the global _df DataFrame.
    """
    aesthetics_group = tuple_to_dict_of_dicts(aesthetics_tuple)
    sym_aest = tuple_to_dict_of_dicts(symbol_aest_tuple) if symbol_aest_tuple else {}
    dual = bool(group_symbol and group_symbol != 'none'
                and group_symbol in _df.columns and sym_aest)

    if lat_col is None or lon_col is None or lat_col not in _df.columns or lon_col not in _df.columns:
        return go.Figure().add_annotation(
            text="Geographic coordinates not available", showarrow=False, font={'size': 20})

    df_map = _df.dropna(subset=[lat_col, lon_col])
    if df_map.empty:
        return go.Figure().add_annotation(
            text="No valid geographic coordinates found", showarrow=False, font={'size': 20})

    def _mk(g, df_sub):
        """Native marker dict (symbols + borders), optional per-point shapes."""
        m = dict(get_marker_dict(g, aesthetics_group))
        if dual:
            m['symbol'] = [sym_aest.get(str(v), sym_aest.get('default', 'circle'))
                           for v in df_sub[group_symbol]]
        return m

    traces = []

    if group == 'none':
        traces.append(go.Scattergeo(
            lat=df_map[lat_col], lon=df_map[lon_col], mode='markers',
            marker=_mk('none', df_map),
            unselected=dict(marker=get_marker_dict(group, aesthetics_group, unselected=True)),
            name=str(group), customdata=df_map['id'], text=str(group), showlegend=legend,
        ))
    elif df_map[group].dtype.kind in 'fi':
        m = dict(get_marker_dict(group, aesthetics_group, df_subset=df_map, legend=legend, continuous=True))
        if 'color' in m and hasattr(m['color'], 'tolist'):
            m['color'] = m['color'].tolist()
        if dual:
            m['symbol'] = [sym_aest.get(str(v), sym_aest.get('default', 'circle'))
                           for v in df_map[group_symbol]]
        traces.append(go.Scattergeo(
            lat=df_map[lat_col], lon=df_map[lon_col], mode='markers', marker=m,
            unselected=dict(marker=get_marker_dict(group, aesthetics_group, unselected=True)),
            name=group, customdata=df_map['id'], text=df_map[group],
            # A colorbar already serves as the "legend" for a continuous scale
            # (matching the 2D/3D scatter plots) — no trace legend entry too.
            showlegend=False,
        ))
    else:
        for g, group_df in _ordered_group_iter(df_map, group, aesthetics_group):
            if group_df.empty:
                continue
            traces.append(go.Scattergeo(
                lat=group_df[lat_col], lon=group_df[lon_col], mode='markers',
                marker=_mk(g, group_df),
                unselected=dict(marker=get_marker_dict(g, aesthetics_group, unselected=True)),
                name=str(g), customdata=group_df['id'], text=group_df[group], showlegend=legend,
            ))

    traces.append(go.Scattergeo(
        lat=[], lon=[], mode='markers',
        marker=dict(size=16, color='rgba(0,0,0,0)', symbol='circle-open',
                    line=dict(width=2.5, color='black')),
        name='__hover_highlight__', showlegend=False, hovertemplate='<extra></extra>',
    ))

    fig = go.Figure(traces)

    geo = dict(
        projection=dict(type='mercator'),
        showland=not blank, landcolor='rgb(243, 243, 243)',
        showocean=not blank, oceancolor=_MAP_OCEAN_COLOR,
        showcoastlines=not blank, coastlinecolor='rgb(204, 204, 204)',
        showcountries=not blank, countrycolor='rgb(210, 210, 210)', countrywidth=0.5,
        showframe=False, bgcolor='rgba(0,0,0,0)',
    )
    # Fit the view to the full sample range (min/max, with a small margin) so
    # every sample is visible at startup. The pane-fill in app.py then extends
    # whichever axis has slack to fill the white space without cropping any point.
    lats = df_map[lat_col].dropna()
    lons = df_map[lon_col].dropna()
    if not lats.empty:
        lat_lo, lat_hi = float(lats.min()), float(lats.max())
        lon_lo, lon_hi = float(lons.min()), float(lons.max())
        pad_lat = max((lat_hi - lat_lo) * 0.05, 0.5)
        pad_lon = max((lon_hi - lon_lo) * 0.05, 0.5)
        geo['lataxis'] = dict(range=[lat_lo - pad_lat, lat_hi + pad_lat])
        geo['lonaxis'] = dict(range=[lon_lo - pad_lon, lon_hi + pad_lon])
    # Plotly centres the map within the pane and letterboxes when the projected
    # aspect differs from the pane. Paint the figure background the ocean colour
    # so the momentary margins (before the fill runs) read as sea — except when
    # blank, which has no "sea" to simulate and should just read as plain white.
    _bg = 'white' if blank else _MAP_OCEAN_COLOR
    fig.update_layout(geo=geo, paper_bgcolor=_bg, plot_bgcolor=_bg)
    return fig


def generate_map_fig_scattergeo(*args, **kwargs):
    """Public entry point for the cached Scattergeo builder — see
    generate_fig_scatter2d's docstring for why this returns a copy."""
    return go.Figure(_generate_map_fig_scattergeo_cached(*args, **kwargs))


