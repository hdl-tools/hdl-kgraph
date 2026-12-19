// #180 negative fixture: one dual-clock module, two instances. `u_cross` puts
// its two sides on different clocks; `u_same` ties both sides to one clock.
// rd_clk_i therefore binds two distinct nets (a #176 collapse site) and the
// module is analysed per instance — which must report the crossing inside
// u_cross and NOTHING inside u_same, where write and read share a clock.
// `single_flop` is instantiated twice on the same clock: no collapse at all.
module dual_flop (
    input  logic wr_clk_i,
    input  logic rd_clk_i,
    input  logic d_i,
    output logic q_o
);
  logic wr_q;
  always_ff @(posedge wr_clk_i) wr_q <= d_i;
  always_ff @(posedge rd_clk_i) q_o <= wr_q;
endmodule

module single_flop (
    input  logic clk,
    input  logic d,
    output logic q
);
  always_ff @(posedge clk) q <= d;
endmodule

module same_clock_top (
    input  logic a_clk,
    input  logic b_clk,
    input  logic d,
    output logic q_cross,
    output logic q_same,
    output logic q1,
    output logic q2
);
  dual_flop u_cross (
      .wr_clk_i(a_clk),
      .rd_clk_i(b_clk),
      .d_i     (d),
      .q_o     (q_cross)
  );
  dual_flop u_same (
      .wr_clk_i(a_clk),
      .rd_clk_i(a_clk),
      .d_i     (d),
      .q_o     (q_same)
  );
  single_flop u_f1 (
      .clk(a_clk),
      .d  (d),
      .q  (q1)
  );
  single_flop u_f2 (
      .clk(a_clk),
      .d  (q1),
      .q  (q2)
  );
endmodule
