// #394: create_clock on a net of the generate copy g.u beside the array u:
// each dleaf divides ca into div and launches a_q on it into cb, so a
// clock-to-clock false path from the clock on div waives that copy only.
module dleaf(input logic ca, cb, d, output logic q);
  logic div, a_q, s1;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) a_q <= d;
  always_ff @(posedge cb) begin s1 <= a_q; q <= s1; end
endmodule
module top(input logic ca, cb, input logic [3:0] d, output logic [3:0] q);
  dleaf u [2:0] (.ca(ca), .cb(cb), .d(d[2:0]), .q(q[2:0]));
  if (1) begin : g
    dleaf u (.ca(ca), .cb(cb), .d(d[3]), .q(q[3]));
  end
endmodule
