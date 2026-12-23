// #429: x and y, from one register process, converge in u past d and e.
module leaf(input logic cb, d, e, output logic q);
  logic t;
  assign t = d ^ e;
  always_ff @(posedge cb) q <= t;
endmodule

module top(input logic ca, cb, d0, d1, output logic q0);
  logic x, y;
  always_ff @(posedge ca) begin
    x <= d0;
    y <= d1;
  end
  leaf u (.cb(cb), .d(x), .e(y), .q(q0));
endmodule
