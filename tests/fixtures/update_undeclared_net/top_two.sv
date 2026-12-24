module top(output logic q, output logic r);
  leaf u(.a(n), .y(q));
  leaf_b v(.a(n), .y(r));
endmodule
