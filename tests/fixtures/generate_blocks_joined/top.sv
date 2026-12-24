// Nets of one name in several generate blocks with clock bits (#661), data bits
// (#632), functions of `ifdef branches (#575) and package tasks (#576).
module joined_leaf(input logic c, x, output logic y);
  always_ff @(posedge c) y <= x;
endmodule

module joined_top(input logic ca, cb, d, output logic q);
  import joined_pkg::*;
  logic       a_q, o0;
  logic [1:0] v;
  wire  [1:0] ck;
  assign ck = {ca, ca};
  always_ff @(posedge ck[0]) a_q <= d;
  always_ff @(posedge ca) v[0] <= d;
  always_ff @(posedge cb) v[1] <= d;
  always_ff @(posedge cb) o0 <= v[1];
  if (1) begin : gg
    logic       a_q, b_q, o1, o2, o3;
    logic [1:0] v;
    wire  [1:0] ck;
    assign ck = {cb, ca};
`ifdef FAST
    function automatic logic f(input logic x); return x; endfunction
`else
    function automatic logic f(input logic x); return x ^ a_q; endfunction
`endif
    always_ff @(posedge ck[0]) put(d, a_q);
    always_ff @(posedge ck[1]) b_q <= d;
    always_ff @(posedge ck[1]) v[0] <= d;
    always_ff @(posedge ck[0]) v[1] <= d;
    always_ff @(posedge ck[1]) o1 <= v[0];
    always_ff @(posedge cb) o2 <= v[1];
    if (1) begin : in
      logic a_q;
      always_ff @(posedge ck[1]) a_q <= f(1'b0);
      always_ff @(posedge ck[1]) o3 <= a_q;
    end
  end
  for (genvar i = 0; i < 2; i++) begin : lp
`ifdef SLOW
    wire  ck;
    logic s;
    assign ck = cb;
    joined_leaf u(.c(ck), .x(a_q), .y(s));
`endif
  end
endmodule
