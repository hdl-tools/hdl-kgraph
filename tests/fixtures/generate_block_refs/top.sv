// A net of a generate block may have the name of one outside it, of one in another
// block, or of a port (#476). A reference means the innermost one around it.
module leaf (input logic ck, input logic d, output logic q);
  always_ff @(posedge ck) q <= d;
endmodule

module top (input logic ca, cb, d, e, output logic [7:0] q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;                 // read by ca and by f only
  function automatic logic f(input logic x);
    return x ^ a_q;
  endfunction

  if (1) begin : own                                // a_q -> cb
    logic a_q;
    always_ff @(posedge ca) a_q <= e;
    always_ff @(posedge cb) q[0] <= a_q;
  end
  if (1) begin : port                               // d -> cb
    logic d;
    always_ff @(posedge ca) d <= e;
    always_ff @(posedge cb) q[1] <= d;
  end
  if (1) begin : sync                               // two flops: s1, s2
    logic s1, s2;
    always_ff @(posedge cb) s1 <= a_q;
    always_ff @(posedge cb) s2 <= s1;
    assign q[2] = s2;
  end
  if (1) begin : lone                               // its own s1, no chain
    logic s1;
    always_ff @(posedge cb) s1 <= e;
    assign q[3] = s1;
  end
  if (1) begin : calls                              // f reads the a_q of top
    logic a_q;
    always_ff @(posedge cb) a_q <= e;
    always_ff @(posedge cb) q[4] <= f(a_q);
    leaf u (.ck(ca), .d(a_q), .q(q[5]));            // a_q of calls -> ca
  end
  for (genvar i = 0; i < 2; i++) begin
    logic a_q;
    always_ff @(posedge ca) a_q <= e;
    if (1) begin : deep                             // a_q of the loop -> cb
      always_ff @(posedge cb) q[6 + i] <= a_q;
    end
  end
endmodule
