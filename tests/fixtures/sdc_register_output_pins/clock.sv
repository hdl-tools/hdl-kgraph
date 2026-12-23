// #403: create_clock on a register's output pin (p1/div_reg/Q). Each dleaf
// divides ca into div and launches a_q on it into cb; p2 runs on other
// clocks (cc -> cd), so the rows tell the copies apart.
module dleaf(input logic ca, cb, d, output logic q);
  logic div, a_q, s1;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) a_q <= d;
  always_ff @(posedge cb) begin s1 <= a_q; q <= s1; end
endmodule
module top(input logic ca, cb, cc, cd, input logic [1:0] d, output logic [1:0] q);
  dleaf p1 (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
  dleaf p2 (.ca(cc), .cb(cd), .d(d[1]), .q(q[1]));
endmodule
