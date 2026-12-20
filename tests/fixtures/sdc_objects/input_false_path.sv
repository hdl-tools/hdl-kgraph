// #271: a false path from an input port; the crossing starts at dq.
module t3(input logic ca, cb, d, output logic q);
  logic dq;
  always_ff @(posedge ca) dq <= d;
  always_ff @(posedge cb) q <= dq;
endmodule
