// The only black box u_bb is in generate block g: a plain u_bb names nothing.
module top(input logic ca, cb, d, output logic q, y);
  logic a, s;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb) s <= a;
  assign q = s;
  if (1) begin : g
    bbcell u_bb (.A(a), .Y(y));
  end
endmodule
