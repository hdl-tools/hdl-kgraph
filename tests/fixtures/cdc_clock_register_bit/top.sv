// One bit of a register is a clock, the others are data (#688). The tests replace
// single lines.
module ff(input logic ck, d, output logic q);
  always_ff @(posedge ck) q <= d;
endmodule

module sub(input logic [2:0] v, input logic d, output logic q);
  always_ff @(posedge v[1]) q <= v[2];
endmodule

module top(input logic ca, cb, d, input logic [1:0] e, output logic z, y, x);
  logic [2:0] g, h;
  always_ff @(posedge ca) g <= {e, d};
  always_ff @(posedge g[1]) z <= g[2];
  always_ff @(posedge ca) h <= {d, e};
  sub u(.v(h), .d(d), .q(y));
  ff w(.ck(g[1]), .d(g[0]), .q(x));
endmodule
