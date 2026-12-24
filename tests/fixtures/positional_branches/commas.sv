// #579: the branches share the comma behind the `endif.
module cap (input logic c, d, output logic q);
  always_ff @(posedge c) q <= d;
endmodule

module leaf #(parameter int W = 1, parameter int D = 2) (input logic [W-1:0] a);
endmodule

module top (input logic ca, cb, d, e, input logic [15:0] x, output logic q);
  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) b_q <= e;
  leaf #(
`ifdef X
    16
`else
    8
`endif
    , 4) l [1:0] (x);
  cap u (cb,
`ifdef X
         a_q
`else
         b_q
`endif
         , q);
endmodule
