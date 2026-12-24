// b_q is synchronized into cb; a_q and c_q are not (#609).
module top (
    input  logic ca, cb, d, s,
    output logic q, r, t
);
  logic a_q, b_q, c_q, s1, s2;
  always_ff @(posedge ca) begin
    a_q <= d;
    b_q <= s;
    c_q <= d;
  end
  always_ff @(posedge cb) begin
    s1 <= b_q;
    s2 <= s1;
  end
  always_ff @(posedge cb) q <= a_q;
  always_ff @(posedge cb) r <= c_q;
  assign t = s2;
endmodule
