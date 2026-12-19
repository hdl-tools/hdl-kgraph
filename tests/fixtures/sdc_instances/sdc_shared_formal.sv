// #223: SDC create_clock evidence must not reach an unrelated clock through a
// formal shared by several instances. Shaped like the validation SoC: a pad
// buffer stub (``assign O = I``, like a vendor IBUF model) on both the
// constrained clock pin and a data pin, and a synchronizer whose data input
// carries that data in one instance and a strobe used as a clock in another.
//
//   tick -> sync2.d_i -> miso -> pad_buf.O <-> pad_buf.I -> clk_pin
//
// Name-level aliasing joins all of those through the shared formals; only
// the per-instance view keeps tick (and sck) apart from clk.
//
// Every flop also has an edge on ``pre`` with no reset template, so its clock
// evidence is the 0.4 two-edge heuristic an SDC create_clock upgrades.

module pad_buf (input wire I, output wire O);
  assign O = I;
endmodule

// A two-flop synchronizer: its clock is clk in every instance.
module sync2 (input wire clk, input wire pre, input wire d_i, output wire q_o);
  reg [1:0] s_q;
  always @(posedge clk or posedge pre) s_q <= {s_q[0], d_i};
  assign q_o = s_q[1];
endmodule

// A flop clocked by its formal: clk in one instance, sck in the other.
module stage (input wire c, input wire pre, input wire d, output reg q);
  always @(posedge c or posedge pre) q <= d;
endmodule

module sdc_shared_top (
  input  wire clk_pin,
  input  wire miso_pin,
  input  wire sck,
  input  wire tick,
  input  wire d,
  input  wire pre,
  output wire miso_s,
  output wire tick_s,
  output wire q_clk,
  output wire q_sck,
  output reg  cnt_q,
  output reg  core_q
);
  wire clk;
  wire miso;
  pad_buf u_clk_buf  (.I(clk_pin),  .O(clk));
  pad_buf u_miso_buf (.I(miso_pin), .O(miso));

  sync2 u_sync_miso (.clk(clk), .pre(pre), .d_i(miso), .q_o(miso_s));
  sync2 u_sync_tick (.clk(clk), .pre(pre), .d_i(tick), .q_o(tick_s));

  stage u_stage_clk (.c(clk), .pre(pre), .d(d), .q(q_clk));
  stage u_stage_sck (.c(sck), .pre(pre), .d(d), .q(q_sck));

  // A slow strobe used as a clock: unconstrained, must stay a heuristic.
  always @(posedge tick or posedge pre) cnt_q <= ~cnt_q;
  always @(posedge clk or posedge pre) core_q <= d;
endmodule
