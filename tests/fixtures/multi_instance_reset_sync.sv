// #201: a reset generated *inside* a module analysed per instance. The leaf
// is instantiated twice with its reset actuals swapped (a collapse), so it is
// expanded per instance; its locally synchronized reset `sync_rst_n` then
// exists once per instance path, and the two copies report identically, so
// they are one reset-tree entry listing both instance paths.
module rsync_leaf (
    input  logic clk_i,
    input  logic a_rst_n_i,
    input  logic b_rst_n_i,
    input  logic d_i,
    output logic q_o
);
  logic sync_rst_n, a_q, b_q;
  always_ff @(posedge clk_i or negedge a_rst_n_i) begin
    if (!a_rst_n_i) sync_rst_n <= 1'b0;
    else            sync_rst_n <= 1'b1;
  end
  always_ff @(posedge clk_i or negedge b_rst_n_i) begin
    if (!b_rst_n_i) a_q <= 1'b0;
    else            a_q <= d_i;
  end
  always_ff @(posedge clk_i or negedge sync_rst_n) begin
    if (!sync_rst_n) b_q <= 1'b0;
    else             b_q <= a_q;
  end
  assign q_o = b_q;
endmodule

module rsync_top (
    input  logic clk_i,
    input  logic por_rst_n,
    input  logic soft_rst_n,
    input  logic d_i,
    output logic q_o
);
  logic mid;
  rsync_leaf u_fwd (
      .clk_i(clk_i), .a_rst_n_i(por_rst_n), .b_rst_n_i(soft_rst_n), .d_i(d_i), .q_o(mid)
  );
  rsync_leaf u_rev (
      .clk_i(clk_i), .a_rst_n_i(soft_rst_n), .b_rst_n_i(por_rst_n), .d_i(mid), .q_o(q_o)
  );
endmodule
