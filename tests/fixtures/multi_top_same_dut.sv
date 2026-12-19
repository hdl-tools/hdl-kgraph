// #180 negative fixture: one dual-clock DUT, two *testbench tops*, each
// driving it from its own pair of clocks. The DUT's clock formals bind several
// distinct nets — a #176 collapse by name — but no single elaboration contains
// two of them, so the merge hides no crossing: the report must stay complete,
// must not expand the DUT per testbench, and must still find the crossing
// inside the DUT itself.
module dut_dual (
    input  logic wr_clk_i,
    input  logic rd_clk_i,
    input  logic d_i,
    output logic q_o
);
  logic wr_q;
  always_ff @(posedge wr_clk_i) wr_q <= d_i;
  always_ff @(posedge rd_clk_i) q_o <= wr_q;
endmodule

module tb_dual_a;
  logic ca, cb, d, q;
  dut_dual u_dut (
      .wr_clk_i(ca),
      .rd_clk_i(cb),
      .d_i     (d),
      .q_o     (q)
  );
endmodule

module tb_dual_b;
  logic cx, cy, d, q;
  dut_dual u_dut (
      .wr_clk_i(cx),
      .rd_clk_i(cy),
      .d_i     (d),
      .q_o     (q)
  );
endmodule
