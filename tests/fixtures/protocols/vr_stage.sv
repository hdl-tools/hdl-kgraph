// #170 fixture: valid/ready handshakes recognised from port names.
// A pass-through stage: the `_i`/`_o` suffixes collapse both pairs to the same
// stem, so the recogniser must split them by role (sink in, source out).
module vr_stage #(
    parameter int W = 8
) (
    input  logic         clk_i,
    input  logic         rst_ni,
    input  logic         valid_i,
    output logic         ready_o,
    input  logic [W-1:0] data_i,
    output logic         valid_o,
    input  logic         ready_i,
    output logic [W-1:0] data_o
);
  assign ready_o = ready_i;
  assign valid_o = valid_i;
  assign data_o  = data_i;
endmodule

// Two prefixed streams plus an AXI-Stream-style port.
module vr_router (
    input  logic       clk,
    input  logic       in_valid,
    output logic       in_ready,
    input  logic [7:0] in_data,
    input  logic       in_last,
    output logic       out_valid,
    input  logic       out_ready,
    output logic [7:0] out_data,
    output logic       m_axis_tvalid,
    input  logic       m_axis_tready,
    output logic [7:0] m_axis_tdata
);
endmodule

// Negative cases: a lone `valid` with no `ready`, and a pair driven the same
// way (both outputs), are not valid-ready groups.
module vr_negative (
    input  logic clk,
    output logic valid,
    output logic done,
    output logic req_valid,
    output logic req_ready
);
endmodule
