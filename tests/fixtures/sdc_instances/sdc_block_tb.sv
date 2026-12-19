// #223: a module expanded per instance path is also driven by a block
// testbench on its own clock. The SDC constrains the chip's clock only, so
// the testbench path is no counter-evidence: tstage's clock edge is backed in
// every chip instance and is promoted.
//
// tstage is expanded because its data formal ``d`` joins two clocks of the
// chip (tick, sck) that only that shared formal connects.

module tstage (input wire c, input wire pre, input wire d, output reg q);
  always @(posedge c or posedge pre) q <= d;
endmodule

module chip (
  input  wire clk,
  input  wire pre,
  input  wire tick,
  input  wire sck,
  output wire q0,
  output wire q1,
  output reg  t_q,
  output reg  s_q
);
  tstage u0 (.c(clk), .pre(pre), .d(tick), .q(q0));
  tstage u1 (.c(clk), .pre(pre), .d(sck),  .q(q1));
  always @(posedge tick or posedge pre) t_q <= ~t_q;
  always @(posedge sck or posedge pre)  s_q <= ~s_q;
endmodule

module tstage_tb;
  reg tb_clk = 0;
  reg pre = 0;
  reg d = 0;
  wire q;
  always #5 tb_clk = ~tb_clk;
  tstage u_dut (.c(tb_clk), .pre(pre), .d(d), .q(q));
endmodule
