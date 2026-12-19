// #180 fixture: the multi-clock module contains a synchronizer submodule, and
// the same synchronizer is also used directly at the top level.
//
// gray_fifo2 is instantiated twice with swapped clocks (the #176 collapse).
// Its rd-side synchronizer `u_sync` is only correct per instance path
// (nested_top.u_ab.u_sync is on b_clk, nested_top.u_ba.u_sync on a_clk), so
// the per-instance expansion must reach *into* the sub-hierarchy, while the
// top-level `u_top_sync` keeps using sync_2ff's real nodes.
module sync_2ff (
    input  logic clk,
    input  logic d,
    output logic q
);
  logic meta;
  always_ff @(posedge clk) meta <= d;
  always_ff @(posedge clk) q <= meta;
endmodule

module gray_fifo2 (
    input  logic wr_clk_i,
    input  logic rd_clk_i,
    input  logic d_i,
    output logic q_o
);
  logic wr_q;
  logic wr_q_sync;
  always_ff @(posedge wr_clk_i) wr_q <= d_i;
  sync_2ff u_sync (
      .clk(rd_clk_i),
      .d  (wr_q),
      .q  (wr_q_sync)
  );
  always_ff @(posedge rd_clk_i) q_o <= wr_q_sync;
endmodule

module nested_top (
    input  logic a_clk,
    input  logic b_clk,
    input  logic d,
    output logic q_ab,
    output logic q_ba,
    output logic q_top
);
  gray_fifo2 u_ab (
      .wr_clk_i(a_clk),
      .rd_clk_i(b_clk),
      .d_i     (d),
      .q_o     (q_ab)
  );
  gray_fifo2 u_ba (
      .wr_clk_i(b_clk),
      .rd_clk_i(a_clk),
      .d_i     (d),
      .q_o     (q_ba)
  );
  sync_2ff u_top_sync (
      .clk(a_clk),
      .d  (d),
      .q  (q_top)
  );
endmodule
