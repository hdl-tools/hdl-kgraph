// #387: create_clock on a Quartus-form net of one array element. Each
// element divides ca into div, launches a_q on div and synchronizes it into
// cb, so a clock-to-clock false path from the clock on div waives it.
//   u[2:0]     an array (one element's div clocked)
//   ub[64:0]   an array past the element cap (64): not split
module dleaf(input logic ca, cb, d, output logic q);
  logic div, a_q, s1;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) a_q <= d;
  always_ff @(posedge cb) begin s1 <= a_q; q <= s1; end
endmodule
module bdleaf(input logic ca, cb, d, output logic q);
  logic div, a_q, s1;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) a_q <= d;
  always_ff @(posedge cb) begin s1 <= a_q; q <= s1; end
endmodule
module top(input logic ca, cb, input logic [2:0] d, input logic [64:0] bd,
           output logic [2:0] q, output logic [64:0] bq);
  dleaf u [2:0] (.ca(ca), .cb(cb), .d(d), .q(q));
  bdleaf ub [64:0] (.ca(ca), .cb(cb), .d(bd), .q(bq));
endmodule
