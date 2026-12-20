// #296: a module instantiated twice whose internal select picks the data of
// one of two clocks. Nothing collapses, so #180 analyses cmux once.
module cmux(input logic ca, cb, cfg, d, output logic q);
  logic a_q, b_q, sel, m;
  always_ff @(posedge ca) sel <= cfg;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) b_q <= d;
  assign m = sel ? b_q : a_q;
  always_ff @(posedge ca) q <= m;
endmodule

module ctop(input logic ca, cb, cfg, d, output logic [1:0] q);
  cmux u0(.ca(ca), .cb(cb), .cfg(cfg), .d(d), .q(q[0]));
  cmux u1(.ca(ca), .cb(cb), .cfg(cfg), .d(d), .q(q[1]));
endmodule
