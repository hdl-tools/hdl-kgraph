// #394: the RDC view. Each rleaf's r_q (ca) resets q (cb) asynchronously;
// g.u sits beside the array u.
module rleaf(input logic ca, cb, d, output logic q);
  logic r_q;
  always_ff @(posedge ca) r_q <= d;
  always_ff @(posedge cb or posedge r_q)
    if (r_q) q <= 1'b0; else q <= d;
endmodule
module top(input logic ca, cb, input logic [3:0] d, output logic [3:0] q);
  rleaf u [2:0] (.ca(ca), .cb(cb), .d(d[2:0]), .q(q[2:0]));
  if (1) begin : g
    rleaf u (.ca(ca), .cb(cb), .d(d[3]), .q(q[3]));
  end
endmodule
