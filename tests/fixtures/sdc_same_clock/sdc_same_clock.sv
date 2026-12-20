// SDC generated clocks that are their source's own clock (#250). Each clock
// mux below passes clk_i through (the other input is a scan clock), so the
// tool keeps its output a domain of its own and the registers on either side
// cross. The constraints (sdc_same_clock.sdc) say:
//   u_mux:  -divide_by 1          -> one clock with clk_i: hidden, counted;
//   u_cmux: -combinational        -> one clock with clk_i: hidden, counted;
//   u_inv:  -divide_by 1 -invert  -> another phase: stays reported;
//   u_div:  -divide_by 2          -> another clock: stays reported.
// A reset launched in clk_i resets a mux_clk and a div_clk register: the
// first reset-domain crossing is one clock too, the second stays reported.

module clk_mux2 (
    input  logic clk0_i,
    input  logic clk1_i,
    input  logic sel_i,
    output logic clk_o
);
  assign clk_o = sel_i ? clk1_i : clk0_i;
endmodule

module sdc_same_clock_top (
    input  logic       clk_i,
    input  logic       scan_clk_i,
    input  logic       scan_mode_i,
    input  logic       rst_ni,
    input  logic [7:0] d_i,
    output logic [7:0] mux_o,
    output logic [7:0] cmux_o,
    output logic [7:0] inv_o,
    output logic [7:0] div_o
);
  logic mux_clk, cmux_clk, inv_clk, div_clk;

  clk_mux2 u_mux (.clk0_i(clk_i), .clk1_i(scan_clk_i), .sel_i(scan_mode_i), .clk_o(mux_clk));
  clk_mux2 u_cmux (.clk0_i(clk_i), .clk1_i(scan_clk_i), .sel_i(scan_mode_i), .clk_o(cmux_clk));
  clk_mux2 u_inv (.clk0_i(clk_i), .clk1_i(scan_clk_i), .sel_i(scan_mode_i), .clk_o(inv_clk));
  clk_mux2 u_div (.clk0_i(clk_i), .clk1_i(scan_clk_i), .sel_i(scan_mode_i), .clk_o(div_clk));

  logic [7:0] in_q, mux_q, cmux_q, inv_q, div_q;

  logic       blk_rst_n;

  // Launched in clk_i.
  always_ff @(posedge clk_i) in_q <= d_i;

  // A reset launched by a clk_i register.
  always_ff @(posedge clk_i or negedge rst_ni)
    if (!rst_ni) blk_rst_n <= 1'b0;
    else blk_rst_n <= 1'b1;

  // clk_i -> each generated clock (and the clk_i reset on two of them).
  always_ff @(posedge mux_clk or negedge blk_rst_n)
    if (!blk_rst_n) mux_q <= '0;
    else mux_q <= in_q;
  always_ff @(posedge cmux_clk) cmux_q <= in_q;
  always_ff @(posedge inv_clk) inv_q <= in_q;
  always_ff @(posedge div_clk or negedge blk_rst_n)
    if (!blk_rst_n) div_q <= '0;
    else div_q <= in_q;

  // Each generated clock -> clk_i.
  always_ff @(posedge clk_i) begin
    mux_o  <= mux_q;
    cmux_o <= cmux_q;
    inv_o  <= inv_q;
    div_o  <= div_q;
  end
endmodule
