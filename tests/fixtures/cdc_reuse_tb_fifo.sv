// #204: a block testbench that instantiates the shared FIFO of cdc_reuse.sv
// directly, five times on its own clocks. Its one clock pair outnumbers the
// SoC's z_clk -> x_clk pair, so ranking by count alone would let this
// testbench-only pair push a pair of the configured design out of the list.
module rp_tb_fifo (
    input  logic clk_w,
    input  logic clk_r,
    input  logic d,
    output logic q
);
  logic q0, q1, q2, q3, q4;
  rp_fifo u_f0 (.wr_clk_i(clk_w), .rd_clk_i(clk_r), .d_i(d), .q_o(q0));
  rp_fifo u_f1 (.wr_clk_i(clk_w), .rd_clk_i(clk_r), .d_i(d), .q_o(q1));
  rp_fifo u_f2 (.wr_clk_i(clk_w), .rd_clk_i(clk_r), .d_i(d), .q_o(q2));
  rp_fifo u_f3 (.wr_clk_i(clk_w), .rd_clk_i(clk_r), .d_i(d), .q_o(q3));
  rp_fifo u_f4 (.wr_clk_i(clk_w), .rd_clk_i(clk_r), .d_i(d), .q_o(q4));
  assign q = q0 ^ q1 ^ q2 ^ q3 ^ q4;
endmodule
