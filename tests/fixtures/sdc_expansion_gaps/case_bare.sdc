# #296: case analysis on the select with no path: every instance (#222),
# which needs -hierarchical since #582.
set_case_analysis 0 [get_nets -hierarchical sel]
