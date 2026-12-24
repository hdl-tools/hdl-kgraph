// A divided clock, as a bit and as one element of a bus; r crosses back to ca.
module top(input logic ca, cb, d, output logic q, bq, mq);
  logic div, r, br, mr;
  logic [1:0] dv, mix;
  logic bus, two;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) r <= d;
  always_ff @(posedge ca) q <= r;
  always_ff @(posedge ca) dv <= dv + 2'd1;
  assign bus = dv[1];
  always_ff @(posedge bus) br <= d;
  always_ff @(posedge ca) bq <= br;
  // The bits of mix have two clocks.
  always_ff @(posedge ca) mix[1] <= ~mix[1];
  always_ff @(posedge cb) mix[0] <= d;
  assign two = mix[1];
  always_ff @(posedge two) mr <= d;
  always_ff @(posedge ca) mq <= mr;
endmodule
