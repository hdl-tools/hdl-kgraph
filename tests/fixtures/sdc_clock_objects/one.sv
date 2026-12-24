// The body of dv in the top level.
module top(input logic ca, cb, d, output logic q);
  logic div, r;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) r <= d;
  always_ff @(posedge ca) q <= r;
endmodule
