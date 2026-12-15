"""
Configuration constants for the interactive PCA application.
"""

# Layout configuration constants
LAYOUT_CONFIG = {
    'pca_time_split': 0.6,  # PCA plot takes 60%, time plot takes 40% (ratio)
    'map_table_split': 0.5,  # Map takes 50%, table takes 50% (ratio)
    'query_field_height': 90,  # Height in pixels
    'table_min_height': 300,  # Minimum height in pixels
    'control_panel_height': 110,  # Height in pixels
    'checkbox_column_width': 60,  # Width in pixels
    'default_column_width': 150  # Width in pixels
}

# Map panel's Style dropdown options — shared between the initial layout
# render (layouts/__init__.py) and the live options/value callback that keeps
# it in sync as View changes (callbacks/plots.py:update_map_style_options),
# so the two can never drift apart. 'Outline' (the vector world/country-
# border render, Scattergeo-only) has no Globe (3D) equivalent — only raster
# imagery/terrain — so it is excluded from the Globe variant.
MAP_STYLE_OPTIONS_FLAT = [
    {'label': 'Outline', 'value': 'outline'},
    {'label': 'Street', 'value': 'street'},
    {'label': 'Satellite', 'value': 'satellite'},
    {'label': 'Physical', 'value': 'physical'},
    {'label': 'None', 'value': 'none'},
]
MAP_STYLE_OPTIONS_GLOBE = [o for o in MAP_STYLE_OPTIONS_FLAT if o['value'] != 'outline']
