module writer (
    input logic c, d,
    input logic [7:0] b
);
  always_ff @(posedge c) begin
    pk::v <= d;
    pk::w <= b;
  end
endmodule

module by_scope (input logic c, output logic q);
  logic m;
  always_ff @(posedge c) begin
    m <= pk::v;
    q <= m;
  end
endmodule

module by_import import pk::*; (input logic c, output logic [7:0] q);
  logic [7:0] m;
  always_ff @(posedge c) begin
    m <= w;
    q <= m;
  end
endmodule

module by_name (input logic c, d, output logic q);
  import outer::v;
  always_ff @(posedge c) q <= v & d;
endmodule

// Its own v hides the one of the package.
module own (input logic c, d, output logic q);
  import pk::*;
  logic v;
  always_ff @(posedge c) begin
    v <= d;
    q <= v;
  end
endmodule

// No net: a parameter, a constant, an enum member, a function.
module constants (input logic c, d, output logic q);
  always_ff @(posedge c) if (d == pk::BUSY) q <= pk::flip(pk::C) & pk::K;
endmodule

module flop (input logic c, r, d, output logic q);
  always_ff @(posedge c or negedge r)
    if (!r) q <= 1'b0;
    else q <= d;
endmodule

module top (
    input  logic ca, cb, rst_n, d,
    input  logic [7:0] b,
    output logic q0, q2, q3, q4, q5, q6, q7,
    output logic [7:0] q1
);
  writer    u_writer  (.c(ca), .d, .b);
  by_scope  u_scope   (.c(cb), .q(q0));
  by_import u_import  (.c(cb), .q(q1));
  by_name   u_name    (.c(cb), .d, .q(q2));
  own       u_own     (.c(cb), .d, .q(q3));
  constants u_const   (.c(cb), .d, .q(q4));
  // Through a port, whole, one bit, and in an expression.
  flop      u_port    (.c(cb), .r(rst_n), .d(pk::v), .q(q5));
  flop      u_bit     (.c(cb), .r(rst_n), .d(pk::w[pk::K]), .q(q6));
  // The clock and the reset of the design, from a package.
  assign pk::clk = ca;
  always_ff @(posedge ca) pk::rst_n <= rst_n;
  logic x;
  flop      u_clock   (.c(pk::clk), .r(pk::rst_n), .d(d), .q(x));
  flop      u_reader  (.c(cb), .r(pk::rst_n), .d(x), .q(q7));
endmodule
