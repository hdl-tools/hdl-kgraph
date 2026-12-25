// #737: `ifdef branches inside a statement, one form per module, and flops whose clock
// events have the same branches: no compile has the `b` of one and the `a` of another.
module cap (input logic c, d, output logic q);
  always_ff @(posedge c) q <= d;
endmodule

module operand (input logic ca, cb, d, output logic q);
  logic a;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb)
    q <= d
`ifdef X
      ^ a
`endif
      ;
endmodule

module condition (input logic ca, cb, d, en, output logic q);
  logic a;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb)
    if (
`ifndef X
      en
`elsif Y
      a
`else
      d
`endif
    ) q <= d;
endmodule

module events (input logic ca, cb, d, output logic q);
  logic a;
  always_ff @(posedge
`ifdef X
    cb
`else
    ca
`endif
  ) a <= d;
  always_ff @(posedge
`ifdef X
    cb
`else
    ca
`endif
  ) q <= a;
endmodule

module clock (input logic ca, cb, d, output logic q);
  logic a, k;
  always_ff @(posedge ca) a <= d;
  assign k =
`ifdef X
    cb
`else
    ca
`endif
    ;
  always_ff @(posedge k) q <= a;
endmodule

module actual (input logic ca, cb, d, output logic q);
  logic a;
  always_ff @(posedge ca) a <= d;
  cap u (
    .c(
`ifdef X
      cb
`else
      ca
`endif
    ),
    .d(a), .q(q)
  );
endmodule

module single (input logic ca, cb, d, output logic q);
  logic a;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb)
`ifdef X
    q <= a;
`else
    q <= d;
`endif
endmodule
