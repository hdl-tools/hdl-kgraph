// #403: clock.sv's leaf as an instance array u[2:0] and in a generate loop
// gl[i].v (#387, #388, #402).
module dleaf(input logic ca, cb, d, output logic q);
  logic div, a_q, s1;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) a_q <= d;
  always_ff @(posedge cb) begin s1 <= a_q; q <= s1; end
endmodule
module top(input logic ca, cb, input logic [2:0] d, input logic [1:0] ld,
           output logic [2:0] q, output logic [1:0] lq);
  dleaf u [2:0] (.ca(ca), .cb(cb), .d(d), .q(q));
  for (genvar i = 0; i < 2; i++) begin : gl
    dleaf v (.ca(ca), .cb(cb), .d(ld[i]), .q(lq[i]));
  end
endmodule
