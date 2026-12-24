// A process whose clock and operand are undeclared; the package is in another file.
module top(output logic q);
  always_ff @(posedge ck) q <= p::f(n);
endmodule
