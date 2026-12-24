// A flop with an asynchronous control that has no reset-like name (#631).
// `a_q` is launched by ca, `en_q` and `q` are clocked by cb. The tests replace
// the line of `q`.
module top (
    input logic ca, cb, d, e, i, rst_n,
    output logic q, p
);
  logic a_q, en_q, a_en;
  logic [1:0] r_q;
  always_ff @(posedge ca) begin
    a_q  <= d;
    a_en <= e;
  end
  always_ff @(posedge cb) begin
    en_q <= e;
    r_q  <= {e, d};
  end
  always_ff @(posedge cb or negedge en_q) if (!en_q || i) q <= 0; else q <= a_q;
endmodule
