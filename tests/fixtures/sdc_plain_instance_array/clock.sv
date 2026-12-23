// #427: create_clock on an instance array's div: each dleaf divides ca into
// div and launches a_q on it into cb.
module dleaf(input logic ca, cb, d, output logic q);
  logic div, a_q, s1;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) a_q <= d;
  always_ff @(posedge cb) begin s1 <= a_q; q <= s1; end
endmodule
module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q);
  dleaf u [1:0] (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
