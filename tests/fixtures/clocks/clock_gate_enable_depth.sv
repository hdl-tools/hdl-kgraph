// #227: crossings into a clock-gate enable behind several combinational
// processes. Each `ge_*` module is its own top with its own two clocks.

// An ICG cell model: a latch (no clock edge: combinational) and the gate.
module ge_icg (input logic clk_i, input logic en_i, output logic gclk_o);
  logic en_l;
  always_latch if (!clk_i) en_l = en_i;
  assign gclk_o = clk_i & en_l;
endmodule

// The issue's reproduction, two processes deep: `seen` reads the net the
// gate's enable is tied to, so clk_a -> clk_b is reported (before #227 the
// enable's fan-in was capped like the clock and nothing was).
// (test_clock_gate_enable_depth.py builds the one- and three-deep variants.)
module ge_two (input logic clk_a, input logic clk_b, input logic req, input logic m1,
               input logic m2, input logic d, output logic q, output logic seen);
  logic req_q, w1, w2, gclk;
  always_ff @(posedge clk_a) req_q <= req;
  assign w1 = req_q & m1;
  assign w2 = w1 & m2;
  always_ff @(posedge clk_b) seen <= w2;
  ge_icg u_cg (.clk_i(clk_b), .en_i(w2), .gclk_o(gclk));
  always_ff @(posedge gclk) q <= d;
endmodule

// An AND-OR clock mux: its select, two processes from a clk_a register and
// read as data by a clk_b flop, is followed at any depth like an enable.
module ge_andor (input logic clk_a, input logic clk_b, input logic d, input logic m,
                 output logic q, output logic s);
  logic sel_q, sel_w, sel, mclk;
  always_ff @(posedge clk_a) sel_q <= d;
  assign sel_w = sel_q & m;
  assign sel = ~sel_w;
  assign mclk = (clk_a & sel) | (clk_b & ~sel);
  always_ff @(posedge mclk) q <= d;
  always_ff @(posedge clk_b) s <= sel;
endmodule

// A `?:` clock mux: nothing tells its select from its data inputs, so the
// select stays on the clock network and takes a launch through one process
// at most. The crossing it hides (`s`) is counted (`clock_capped_count`).
// The mux output read as data (`k`) is a clock net: never a crossing.
module ge_ternary (input logic clk_a, input logic clk_b, input logic d, input logic m,
                   output logic q, output logic s, output logic k);
  logic sel_q, sel_w, sel, mclk;
  always_ff @(posedge clk_a) sel_q <= d;
  assign sel_w = sel_q & m;
  assign sel = ~sel_w;
  assign mclk = sel ? clk_a : clk_b;
  always_ff @(posedge mclk) q <= d;
  always_ff @(posedge clk_b) s <= sel;
  always_ff @(posedge clk_b) k <= mclk;
endmodule

// A gate whose clock term comes through a `?:` mux that clocks nothing
// itself: the term a clock reaches is the clock term, `en` the enable.
module ge_muxed_gate (input logic clk_a, input logic clk_b, input logic pick, input logic d,
                      input logic m1, input logic m2, output logic q, output logic seen);
  logic en_q, e1, en, mclk, gclk;
  always_ff @(posedge clk_a) en_q <= d;
  assign e1 = en_q & m1;
  assign en = e1 & m2;
  assign mclk = pick ? clk_a : clk_b;
  assign gclk = mclk & en;
  always_ff @(posedge gclk) q <= d;
  always_ff @(posedge clk_b) seen <= en;
endmodule
