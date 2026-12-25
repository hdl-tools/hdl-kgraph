module bit_of #(parameter int I = 1) (input logic ck, input logic [1:0] n, output logic q);
  always_ff @(posedge ck) q <= n[I];
endmodule
module top(input logic ca, cb, a, b, output logic q, s, t, output logic [1:0] p);
  logic [1:0] v, w, x, y;
  always_ff @(posedge ca) {v[0], w[0], x[0], y[0]} <= {4{a}};
  always_ff @(posedge cb) {v[1], w[1], x[1], y[1]} <= {4{b}};
  always_ff @(posedge cb) q <= v[`IDX];
  always_ff @(posedge cb) p <= w[`RANGE];
  bit_of #(.I(`IDX)) u_bit (.ck(cb), .n(x), .q(s));
  always_ff @(posedge cb) t <= y[`SAME];
endmodule
