// #632: bit 1 of `v` has no writer that the graph records. The row that `v[2]`, a
// register of `ca`, gives the reader in `cb` stays: something may write the bit.

module u_hier (input logic ck);
  always_ff @(posedge ck) u_by_path.v[1] <= 1;
endmodule

module u_stub (input logic ck, output logic o);
endmodule

module u_src (input logic ck, d);
  logic r;
  always_ff @(posedge ck) r <= d;
endmodule

module u_and (input logic ck, x, input logic [1:0] v, output logic q);
  logic t;
  assign t = x & v[0];
  always_ff @(posedge ck) q <= t;
endmodule

module u_through (input logic ck, output logic o);
  logic c;
  u_stub u (.ck(ck), .o(c));
  assign o = c;
endmodule

module u_nothing (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [2:0] v;
  always_ff @(posedge cb) v[0] <= e;
  always_ff @(posedge ca) v[2] <= d;
  always_ff @(posedge cb) p <= v[1];
endmodule

module u_by_path (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [2:0] v;
  always_ff @(posedge cb) v[0] <= e;
  always_ff @(posedge ca) v[2] <= d;
  u_hier u (.ck(ca));
  always_ff @(posedge cb) p <= v[1];
endmodule

module u_black_box (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [2:0] v;
  always_ff @(posedge cb) v[0] <= e;
  always_ff @(posedge ca) v[2] <= d;
  bbox u (.ck(ca), .o(v[1]));
  always_ff @(posedge cb) p <= v[1];
endmodule

module u_empty_module (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [2:0] v;
  always_ff @(posedge cb) v[0] <= e;
  always_ff @(posedge ca) v[2] <= d;
  u_stub u (.ck(ca), .o(v[1]));
  always_ff @(posedge cb) p <= v[1];
endmodule

module u_empty_module_behind (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [2:0] v;
  always_ff @(posedge cb) v[0] <= e;
  always_ff @(posedge ca) v[2] <= d;
  u_through u (.ck(ca), .o(v[1]));
  always_ff @(posedge cb) p <= v[1];
endmodule

module u_constant (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [2:0] v;
  always_ff @(posedge cb) v[0] <= e;
  always_ff @(posedge ca) v[2] <= d;
  assign v[1] = 1'b0;
  always_ff @(posedge cb) p <= v[1];
endmodule

module u_initial (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [2:0] v;
  always_ff @(posedge cb) v[0] <= e;
  always_ff @(posedge ca) v[2] <= d;
  initial v[1] = 0;
  always_ff @(posedge cb) p <= v[1];
endmodule

module u_one_of_a_range (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [3:0] v;
  always_ff @(posedge ca) v[3] <= d;
  always_ff @(posedge cb) v[0] <= e;
  always_ff @(posedge cb) v[1] <= e;
  always_ff @(posedge cb) p <= ^v[2:1];
endmodule

module u_behind_an_assign (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [2:0] v;
  logic x;
  always_ff @(posedge cb) v[0] <= e;
  always_ff @(posedge ca) v[2] <= d;
  assign x = v[1] & e;
  always_ff @(posedge cb) p <= x;
endmodule

module u_reset (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [2:0] v;
  always_ff @(posedge cb) v[0] <= e;
  always_ff @(posedge ca) v[2] <= d;
  always_ff @(posedge cb or negedge v[1]) if (!v[1]) p <= 0; else p <= d;
endmodule

module u_input_by_path (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge cb) v[0] <= e;
  always_ff @(posedge ca) v[1] <= d;
  u_src s0 (.ck(ca), .d(d));
  u_and u (.ck(cb), .x(s0.r), .v(v), .q(p));
endmodule

module u_declared_value (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [2:0] v = 0;
  always_ff @(posedge cb) v[0] <= e;
  always_ff @(posedge ca) v[2] <= d;
  always_ff @(posedge cb) p <= v[1];
endmodule

module u_declared_by_path (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [2:0] v = s0.r;
  u_src s0 (.ck(ca), .d(d));
  always_ff @(posedge cb) v[0] <= e;
  always_ff @(posedge ca) v[2] <= d;
  always_ff @(posedge cb) p <= v[1];
endmodule
