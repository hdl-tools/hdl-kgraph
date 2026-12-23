// #401: create_clock on u/div beside the generate copy g.u: each dleaf
// divides ca into div and launches a_q on it into cb.
module dleaf(input logic ca, cb, d, output logic q);
  logic div, a_q, s1;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) a_q <= d;
  always_ff @(posedge cb) begin s1 <= a_q; q <= s1; end
endmodule
module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q);
  dleaf u (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
  if (1) begin : g
    dleaf u (.ca(ca), .cb(cb), .d(d[1]), .q(q[1]));
  end
endmodule
