// #723: `u1.rb` of top is the register of m3. `u0.rb` of m3 is the one of m2 for
// top.u1, and the one of m3 for the instances in m2.
module m3 (input logic c, d);
  logic rb, q;
  always_ff @(posedge c) rb <= d;
  always_ff @(posedge top.ca) q <= u0.rb;
endmodule

module m2 (input logic c, d);
  logic rb;
  always_ff @(posedge c) rb <= d;
  m3 u0 (.c(c), .d(d));
endmodule

module top (input logic ca, cb, d, output logic s);
  m2 u2 (.c(cb), .d(d));
  m2 u0 (.c(cb), .d(d));
  m3 u1 (.c(cb), .d(d));
  always_ff @(posedge ca) s <= u1.rb;
endmodule
