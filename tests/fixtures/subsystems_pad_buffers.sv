// #201: one input-buffer cell on the clock pad and on the reset pad. The
// name-level aliasing merges the two through the cell's shared formal `O`, so
// the reset read as a clock; the resolved views keep them apart and the
// subsystems sharing the reset are related by `shared_reset`.
module spb_ibuf (input logic I, output logic O);
  assign O = I;
endmodule

module spb_core (
    input  logic clk_i,
    input  logic rst_ni,
    input  logic d_i,
    output logic q_o
);
  always_ff @(posedge clk_i or negedge rst_ni) begin
    if (!rst_ni) q_o <= 1'b0;
    else         q_o <= d_i;
  end
endmodule

module spb_top (
    input  logic clk_pad,
    input  logic rst_pad_n,
    input  logic d_i,
    output logic q_o
);
  logic clk, rst_n, mid;
  spb_ibuf u_clk_ibuf (.I(clk_pad), .O(clk));
  spb_ibuf u_rst_ibuf (.I(rst_pad_n), .O(rst_n));
  spb_core u_core (.clk_i(clk), .rst_ni(rst_n), .d_i(d_i), .q_o(mid));
  spb_core u_mon  (.clk_i(clk), .rst_ni(rst_n), .d_i(mid), .q_o(q_o));
endmodule
